"""Support: which clusters float, rest loose or sit off their studs, and how to fix them.

Bodies attach only where pyldraw3 confirms mated connectors, so every part of a
model belongs to one cluster: the parts its connectors hold together. Here each
cluster besides the largest (the main structure) gets one status:

- ``misaligned``: its studs or sockets lie 0.5 to 12 LDU from complementary ones of
  another cluster. The offset most of them share is ``move_ldu``, the move that
  seats ``seats`` of them: half-stud and plate-height slips are the usual cause.
- ``grounded``: it stands on the ground (the model's lowest level).
- ``loose``: it touches another cluster without connectors holding it.
- ``floating``: it touches nothing. ``drop_ldu`` is how far it would fall, ``onto``
  the part it would land on (``null`` for the ground).

``move_ldu`` is the fix, as a change to the position on the cluster's ``edit`` line:
a whole submodel instance's placement, else its first part's line. It is given in
that line's own coordinates (its section's frame, turned or mirrored per instance);
``move_world_ldu`` is the same move in the world.

Connectors that coincide but did not mate are counted as ``unmatched_connectors``:
a connector-matching gap to fix in the tool, not a reason to move the part.
Everything is in LDraw world coordinates and LDU.
"""

from __future__ import annotations

from collections import Counter, defaultdict

import numpy as np
from ldraw import ConnectionKind, ConnectionSource
from scipy.spatial import cKDTree

from .importer import import_ldraw
from .interference import TOLERANCE, Scene, part_summary

# How far a misplaced connector may be from its mate (LDU): just over half a stud.
SEAT_RADIUS = 12.0
# Offsets within this (LDU) count as the same move; shorter ones as coincident.
SEAT_STEP = 0.5
# Mated stud and socket axes are parallel within 2 degrees, like pyldraw3's tolerance.
PARALLEL = np.cos(np.radians(2.0))
# A stud is 4 LDU long when its feature does not say.
STUD_LENGTH = 4.0
DOWN = np.array([0.0, 1.0, 0.0])  # LDraw +Y


def support(path, *, library=None, shadows=None, sections=None, cache=None, imported=None):
    """Each cluster's status and fix hint; see the module docstring.

    ``imported`` reuses an ``import_ldraw`` result made from the same input, library,
    shadows and sections.
    """
    if imported is None:
        imported = import_ldraw(
            path,
            library=library,
            shadows=shadows,
            sections=sections,
            cache=cache,
        )
    # Geometry only: the connectors come placed from the import, not from a second
    # library load that would parse every part's connector metadata again.
    scene = Scene(path, library=library, sections=sections, cache=cache)
    clusters = _clusters(imported.report)
    if len(clusters) and sum(len(c) for c in clusters) != len(scene.occurrences):
        raise ValueError("The import does not match this input and selection")
    ground = float(scene.high[:, 1].max()) if len(scene.occurrences) else 0.0
    cluster_of = np.empty(len(scene.occurrences), dtype=int)
    for k, members in enumerate(clusters):
        cluster_of[members] = k
    features = _Features(scene, imported.placed)
    neighbours = defaultdict(set)
    for a, b in scene.overlapping(margin=TOLERANCE):
        if cluster_of[a] != cluster_of[b]:
            neighbours[a].add(b)
            neighbours[b].add(a)
    reports = []
    for k, members in enumerate(clusters):
        report = _describe(scene, members, ground)
        if k == 0:
            report["status"] = "main"
            reports.append(report)
            continue
        inside = set(members)
        seat = features.seat(members, inside)
        report |= seat
        report["touching"] = any(
            scene.touching(a, b) for a in members for b in neighbours[a] if b not in inside
        )
        if not report["touching"] and not report["grounded"]:
            report |= _drop(scene, members, inside, ground)
        if "move_ldu" in report:
            report["status"] = "misaligned"
        elif report["grounded"]:
            report["status"] = "grounded"
        elif report["touching"]:
            report["status"] = "loose"
        else:
            report["status"] = "floating"
        _to_line(scene, members, report)
        reports.append(report)
    failing = [r for r in reports if r["status"] in ("misaligned", "floating")]
    return {
        "source": str(path),
        "occurrence_count": len(scene.occurrences),
        "ground_ldu": round(ground, 2),
        "statuses": dict(Counter(r["status"] for r in reports)),
        "passed": not failing,
        "clusters": reports,
    }


def _to_line(scene, members, report):
    """``move_ldu``: the change to the edit line's position that fixes the cluster.

    Misaligned clusters move onto their mates, floating ones straight down by their
    drop. The edit line's coordinates live in its section's frame, which may be
    turned or mirrored per instance; ``move_world_ldu`` is the same move in the world.
    """
    if report["status"] == "misaligned":
        world = report["move_ldu"]
    elif report["status"] == "floating":
        world = [0.0, report["drop_ldu"], 0.0]  # LDraw +Y is down.
    else:
        return
    edit = report["edit"]["id"]
    member = next(
        i for i in members if scene.document.occurrence_id(scene.occurrences[i]).startswith(edit)
    )
    local = scene.to_line(member, world, depth=edit.count("/"))
    report["move_world_ldu"] = [_number(round(float(x), 2)) for x in world]
    report["move_ldu"] = [_number(round(float(x), 2)) for x in local]


def _clusters(report):
    """Occurrence indices per free root body, largest first (ties: source order)."""
    parent = {body["name"]: body["parent"] for body in report["bodies"]}

    def root(name):
        while parent[name] is not None:
            name = parent[name]
        return name

    members = defaultdict(list)
    for occurrence in report["occurrences"]:
        members[root(occurrence["body"])].append(occurrence["index"])
    return sorted((sorted(m) for m in members.values()), key=lambda m: (-len(m), m[0]))


def _describe(scene, members, ground):
    parts = [scene.part(i) for i in members]
    lowest = float(scene.high[members, 1].max())
    edit = _edit(scene, members)
    parent = edit["id"].rpartition("/")[0]
    placement = scene.document.instances.get(parent) if parent else None
    return {
        "size": len(members),
        "root": parts[0],
        "edit": edit,
        # The submodel placement the edit line sits in: one per instance.
        "placed_at": placement["line"] if placement else None,
        "lines": sorted({p["line"] for p in parts if p["line"] is not None}),
        "grounded": lowest >= ground - TOLERANCE,
    }


def _edit(scene, members):
    """The line to change: a whole submodel instance's placement, else the first part's."""
    ids = [scene.document.occurrence_id(scene.occurrences[i]).split("/") for i in members]
    prefix = []
    for steps in zip(*ids):
        if len(set(steps)) != 1:
            break
        prefix.append(steps[0])
    while prefix:
        instance = "/".join(prefix)
        inside = [
            i
            for i in range(len(scene.occurrences))
            if scene.document.occurrence_id(scene.occurrences[i]).startswith(instance + "/")
        ]
        if len(inside) == len(members) and instance in scene.document.instances:
            node = scene.document.instances[instance]
            if node["kind"] != "part":
                return part_summary(node)
        prefix.pop()
    return scene.part(members[0])


class _Features:
    """Placed studs (as base-to-tip segments) and sockets of every occurrence.

    Measure seating moves to the inner end of an LDCad socket so a hovering
    plate moves far enough to seat the entire stud.
    """

    def __init__(self, scene, placed):
        studs, sockets = [], []
        for occurrence in placed:
            index = occurrence.index
            for feature in occurrence.connections:
                p, a = feature.position, feature.axis
                position, axis = np.array([p.x, p.y, p.z]), np.array([a.x, a.y, a.z])
                if feature.kind is ConnectionKind.STUD:
                    length = feature.length or STUD_LENGTH
                    studs.append((index, position, axis, length))
                elif feature.kind is ConnectionKind.STUD_RECEPTACLE:
                    if not feature.centered and feature.source in (
                        ConnectionSource.LDCAD_SHADOW,
                        ConnectionSource.LDCAD_INLINE,
                    ):
                        position = position + axis * feature.length
                    sockets.append((index, position, axis))
        self.scene = scene
        self.stud_owner = np.array([s[0] for s in studs], dtype=int)
        self.stud_base = np.array([s[1] for s in studs]).reshape(-1, 3)
        self.stud_axis = np.array([s[2] for s in studs]).reshape(-1, 3)
        self.stud_length = np.array([s[3] for s in studs], dtype=float)
        self.socket_owner = np.array([s[0] for s in sockets], dtype=int)
        self.socket_point = np.array([s[1] for s in sockets]).reshape(-1, 3)
        self.socket_axis = np.array([s[2] for s in sockets]).reshape(-1, 3)
        middle = self.stud_base + self.stud_axis * (self.stud_length[:, None] / 2)
        self.stud_tree = cKDTree(middle) if len(studs) else None
        self.socket_tree = cKDTree(self.socket_point) if len(sockets) else None

    def _gap(self, stud, socket):
        """From the closest point of the stud's axis segment to the socket point."""
        base, axis = self.stud_base[stud], self.stud_axis[stud]
        along = np.clip((self.socket_point[socket] - base) @ axis, 0, self.stud_length[stud])
        return self.socket_point[socket] - (base + along * axis)

    def seat(self, members, inside):
        """The move that seats most of the cluster's studs and sockets, and coincident misses."""
        votes, coincident, targets = Counter(), 0, {}

        def vote(source, move, other):
            nonlocal coincident
            if np.linalg.norm(move) < SEAT_STEP:
                coincident += 1
                return
            key = tuple(float(x) for x in np.round(move / SEAT_STEP) * SEAT_STEP)
            if key not in source:
                source.add(key)
                votes[key] += 1
                targets.setdefault(key, other)

        if self.socket_tree is not None:
            for stud in np.flatnonzero(np.isin(self.stud_owner, members)):
                middle = self.stud_base[stud] + self.stud_axis[stud] * self.stud_length[stud] / 2
                found = set()
                for socket in self.socket_tree.query_ball_point(middle, SEAT_RADIUS):
                    other = int(self.socket_owner[socket])
                    aligned = abs(self.stud_axis[stud] @ self.socket_axis[socket]) >= PARALLEL
                    if other not in inside and aligned:
                        vote(found, self._gap(stud, socket), other)  # Move the stud onto it.
        if self.stud_tree is not None:
            for socket in np.flatnonzero(np.isin(self.socket_owner, members)):
                found = set()
                for stud in self.stud_tree.query_ball_point(self.socket_point[socket], SEAT_RADIUS):
                    other = int(self.stud_owner[stud])
                    aligned = abs(self.stud_axis[stud] @ self.socket_axis[socket]) >= PARALLEL
                    if other not in inside and aligned:
                        vote(found, -self._gap(stud, socket), other)  # Move the socket onto it.
        result = {"unmatched_connectors": coincident}
        if votes:
            move, seats = max(votes.items(), key=lambda item: (item[1], -np.linalg.norm(item[0])))
            result |= {
                "move_ldu": [_number(x) for x in move],
                "seats": seats,
                "seat_on": self.scene.part(targets[move]),
            }
        return result


def _drop(scene, members, inside, ground):
    """How far the cluster falls straight down, and onto which part."""
    lowest = float(scene.high[members, 1].max())
    origins = np.vstack([scene.samples(i) for i in members])
    origins = origins[origins[:, 1] >= lowest - 2 * TOLERANCE]
    low = scene.low[members].min(axis=0)
    high = scene.high[members].max(axis=0)
    best, onto = ground - lowest, None
    for b in range(len(scene.occurrences)):
        if b in inside or scene.low[b, 1] < lowest - TOLERANCE:
            continue
        if np.any(scene.low[b, [0, 2]] > high[[0, 2]]) or np.any(
            scene.high[b, [0, 2]] < low[[0, 2]]
        ):
            continue
        hit = scene.ray_down(b, origins)
        if hit is not None and hit < best:
            best, onto = hit, b
    return {
        "drop_ldu": round(max(best, 0.0), 2),
        "onto": None if onto is None else scene.part(onto),
    }


def _number(x):
    return int(x) if float(x).is_integer() else x
