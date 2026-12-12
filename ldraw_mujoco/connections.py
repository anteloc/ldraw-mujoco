"""Mated LDraw connections between placed parts, reduced to rigid, hinge or ball links.

pyldraw3 owns the connection features (primitives and LDCad shadow metas) and
their matching. This module places the features of each occurrence, keeps the
matches pyldraw3 confirms, and decides how two bodies are joined. Everything
here is in LDraw world coordinates (LDU, Y down). The importer turns links into
MuJoCo bodies and joints.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, replace

import networkx as nx
import numpy as np
from ldraw import (
    ConnectionContact,
    ConnectionFreedom,
    ConnectionKind,
    ConnectionSource,
    ConnectionStatus,
    CylindricalCaps,
    CylindricalProfile,
    Matrix,
    OccurrenceAttribution,
    OccurrenceGeometry,
    SectionShape,
    Vector,
)
from ldraw.inspection import (
    _best_strict_candidate,
    _candidate_occurrence_pairs,
    _contact_status,
    _entry_face_residual,
    _paired_contacts,
    transformed_bounds,
)
from networkx.utils import UnionFind

from .geometry import normalized, vector

# Assumption: clutch (studs) and press fits (tyres on rims) never move or break.
RIGID_KINDS = frozenset(
    {
        ConnectionKind.STUD,
        ConnectionKind.STUD_RECEPTACLE,
        ConnectionKind.RIM_SEAT,
        ConnectionKind.TYRE_BEAD,
    }
)
# Cross-sections that cannot turn inside one another: Technic axles, square pegs.
ROLL_LOCKED = frozenset({SectionShape.AXLE, SectionShape.SQUARE})
# Deviation of a source matrix from a rotation that still counts as rounding.
ROUNDING = 1e-2
# How far mated connectors may be apart (LDU). pyldraw3's default, 0.25, misses
# rounded placements such as 0.33 LDU in 6399-1; studs are 20 LDU apart.
TOLERANCE = 0.5
# Hinge contacts between two bodies share one axis: pyldraw3's 2 degree angular
# tolerance and 1 LDU (0.4 mm) from the axis line.
ANGULAR_TOLERANCE = 2.0  # Degrees.
PARALLEL = np.cos(np.radians(ANGULAR_TOLERANCE))
COLLINEAR = 1.0
# Rigid links join bodies first, so rigidly connected parts form one cluster.
PRIORITY = {"rigid": 0, "hinge": 1, "ball": 2}

LDCAD = frozenset({ConnectionSource.LDCAD_SHADOW, ConnectionSource.LDCAD_INLINE})
# A proper rotation that reverses a feature's +Y axis.
REVERSE = Matrix([[1, 0, 0], [0, -1, 0], [0, 0, -1]])
# A stud: radius 6 LDU (pyldraw3 allows 0.25 off) and 4 LDU long.
STUD_RADIUS, STUD_LENGTH = 6.0, 4.0


@dataclass(frozen=True, eq=False)
class Link:
    """How two bodies are joined, in LDraw world coordinates (LDU)."""

    kind: str  # "rigid", "hinge" or "ball"
    point: np.ndarray  # A point on the hinge axis, or the ball center.
    axis: np.ndarray  # Unit hinge axis; unused by rigid and ball links.
    contacts: tuple[ConnectionContact, ...]  # pyldraw3's evidence.


def place(parts, occurrences, skip=frozenset()):
    """Each library part occurrence with its connector features placed in the world.

    ``occurrences`` are pyldraw3 ``ModelOccurrence`` objects; each result keeps its
    position in that list as ``index``. References in ``skip`` (document-local DATs)
    have no library connectors and are left out.
    """
    return tuple(
        _placed(index, occurrence, parts)
        for index, occurrence in enumerate(occurrences)
        if normalized(occurrence.reference) not in skip
    )


def mated_contacts(placed, count):
    """All contacts pyldraw3 finds between ``placed`` parts, out of ``count`` occurrences.

    The same contacts as ``ModelInspection.connection_contacts``, from the same
    pyldraw3 tests, only faster. Speed workaround for pyldraw3 1.7.0 (its private
    helpers are pinned with it); remove once pyldraw3 narrows its own searches. For
    every candidate pair of parts, pyldraw3 tests every stud of one part against
    the other, and then compares each stud with every socket of the other. A stud
    can only pass if it lies inside the other part's box grown by the tolerance
    (``_entry_face_residual``), and a socket only if it lies within the tolerance
    of the stud's axis line (``connection_residual``'s ``distance``). On a
    2,175-part garden, 98.4 % of 1.6 million stud tests and almost all of 1.07
    million socket comparisons failed that way; here they are left out before
    pyldraw3 runs its tests. Other connectors go through pyldraw3 unchanged.
    """
    connectors = [_Connectors(occurrence) for occurrence in placed]
    contacts = []
    for first, second in _candidate_occurrence_pairs(placed, tolerance=TOLERANCE):
        a, b = connectors[first], connectors[second]
        # pyldraw3's order: a's studs into b, b's studs into a, then other connectors.
        found = itertools.chain(
            a.studs_into(b, first_is_stud=True),
            b.studs_into(a, first_is_stud=False),
            _paired_contacts(
                a.others, b.others, tolerance=TOLERANCE, angular_tolerance=ANGULAR_TOLERANCE
            ),
        )
        # Contacts refer to the occurrences as given, not to the copies without studs.
        original = {a.occurrence.index: a.occurrence, b.occurrence.index: b.occurrence}
        contacts.extend(
            replace(
                contact,
                first_occurrence=original[contact.first_occurrence.index],
                second_occurrence=original[contact.second_occurrence.index],
            )
            for contact in found
        )
    # pyldraw3's own order.
    return tuple(
        sorted(
            contacts,
            key=lambda contact: (
                contact.first_occurrence.index,
                contact.second_occurrence.index,
                contact.first.feature_id or "",
                contact.second.feature_id or "",
            ),
        )
    )


class _Connectors:
    """One placed occurrence's studs and sockets as arrays, to narrow pyldraw3's tests."""

    def __init__(self, occurrence):
        self.occurrence = occurrence
        connections = occurrence.connections
        studs = (ConnectionKind.STUD, ConnectionKind.STUD_RECEPTACLE)
        self.studs = tuple(f for f in connections if f.kind is ConnectionKind.STUD)
        self.sockets = tuple(f for f in connections if f.kind is ConnectionKind.STUD_RECEPTACLE)
        self.stud_points = np.array([vector(f.position) for f in self.studs]).reshape(-1, 3)
        self.socket_points = np.array([vector(f.position) for f in self.sockets]).reshape(-1, 3)
        # Everything but studs and sockets, for pyldraw3's generic matching.
        self.others = replace(
            occurrence, connections=tuple(f for f in connections if f.kind not in studs)
        )
        # Where pyldraw3's entry-face test can pass: this part's local box grown by the
        # tolerance (plus float slack), in its own frame.
        self.frame = None
        matrix = np.array(occurrence.occurrence.matrix.rows, dtype=float)
        bounds = occurrence.local.bounds
        if bounds is not None and abs(np.linalg.det(matrix)) > 1e-12:
            self.frame = (
                np.linalg.inv(matrix),
                vector(occurrence.occurrence.position),
                vector(bounds.min) - TOLERANCE - 1e-6,
                vector(bounds.max) + TOLERANCE + 1e-6,
            )

    def studs_into(self, other, *, first_is_stud):
        """pyldraw3 1.7.0's ``_strict_stud_direction``, on the studs and sockets that can pass."""
        if not self.studs or not other.sockets:
            return
        if other.frame is None:
            near = self.studs  # pyldraw3 decides; no test can be skipped.
        else:
            inverse, position, low, high = other.frame
            local = (self.stud_points - position) @ inverse.T
            reach = np.all((local >= low) & (local <= high), axis=1)
            near = tuple(itertools.compress(self.studs, reach))
        for stud in near:
            entry = _entry_face_residual(stud, other.occurrence, tolerance=TOLERANCE)
            if entry is None:
                continue
            # A socket off the stud's axis line by more than the tolerance never matches.
            axis = vector(stud.axis)
            offset = other.socket_points - vector(stud.position)
            off_axis = np.linalg.norm(offset - np.outer(offset @ axis, axis), axis=1)
            sockets = tuple(itertools.compress(other.sockets, off_axis <= TOLERANCE + 1e-6))
            best = _best_strict_candidate(
                stud, sockets, tolerance=TOLERANCE, angular_tolerance=ANGULAR_TOLERANCE
            )
            if best is None:
                continue
            socket, residual = best
            entry_gap, penetration = entry
            residual = replace(residual, entry_face_gap=entry_gap, penetration=penetration)
            yield ConnectionContact(
                first_occurrence=self.occurrence if first_is_stud else other.occurrence,
                second_occurrence=other.occurrence if first_is_stud else self.occurrence,
                first=stud if first_is_stud else socket,
                second=socket if first_is_stud else stud,
                residual=residual,
                status=_contact_status(stud, socket),
            )


def body_links(contacts, body_of):
    """One link per pair of bodies joined by confirmed contacts.

    ``body_of[i]`` is the body index of occurrence ``i``. Contacts within one
    body and unconfirmed (heuristic-only) contacts are ignored.
    """
    pairs = {}
    for contact in contacts:
        if contact.status is not ConnectionStatus.CONFIRMED:
            continue
        a = body_of[contact.first_occurrence.index]
        b = body_of[contact.second_occurrence.index]
        if a != b:
            pairs.setdefault((min(a, b), max(a, b)), []).append(_link(contact))
    return {pair: _combine(links) for pair, links in sorted(pairs.items())}


def forest(count, links):
    """Choose which links form the body trees; the remaining ones close loops.

    Rigid links are taken first, so rigidly connected bodies always form one
    exactly rigid cluster, and a joint inside a cluster is locked and dropped.
    A joint between two clusters that other links already join closes a loop.
    Each tree is rooted at its lowest body index.

    Returns ``(tree, loops)``. ``tree`` lists ``(body, parent, link)`` with
    parents first; roots have ``parent`` and ``link`` set to ``None``. ``loops``
    lists ``(a, b, link)``.
    """
    # Kruskal's algorithm in an explicit, deterministic order: rigid first, then by pair.
    joined, rigid = UnionFind(range(count)), UnionFind(range(count))
    graph = nx.Graph()
    graph.add_nodes_from(range(count))
    loops = []
    for (a, b), link in sorted(links.items(), key=lambda item: (PRIORITY[item[1].kind], item[0])):
        if joined[a] != joined[b]:
            joined.union(a, b)
            if link.kind == "rigid":
                rigid.union(a, b)
            graph.add_edge(a, b, link=link)
        elif rigid[a] != rigid[b]:
            loops.append((a, b, link))
    tree = []
    for root in sorted(min(component) for component in nx.connected_components(graph)):
        tree.append((root, None, None))
        tree.extend(
            (child, parent, graph.edges[parent, child]["link"])
            for parent, child in nx.bfs_edges(graph, root)
        )
    return tree, loops


def _link(contact):
    """One mated pair: rigid, a hinge about the feature axis, or a ball.

    LDCad's slide option is an editing aid, not a physical freedom: friction
    holds the axial position, so links never slide.
    """
    first, second = contact.first, contact.second
    freedoms = first.freedoms | second.freedoms
    if {first.kind, second.kind} & RIGID_KINDS or (_roll_locked(first) and _roll_locked(second)):
        kind = "rigid"
    elif ConnectionFreedom.FREE_ROTATE in freedoms:
        kind = "ball"
    elif freedoms & {ConnectionFreedom.ROTATE, ConnectionFreedom.DISCRETE_ROTATE}:
        kind = "hinge"
    else:
        kind = "rigid"
    return Link(kind, vector(first.position), vector(first.axis), (contact,))


def _roll_locked(feature):
    profile = feature.profile
    return isinstance(profile, CylindricalProfile) and profile.primary_shape in ROLL_LOCKED


def _combine(links):
    """All links between two bodies: a shared hinge axis or ball center keeps
    the joint. Anything else, such as two pins on different axes, is rigid."""
    contacts = tuple(contact for link in links for contact in link.contacts)
    rigid = Link("rigid", links[0].point, links[0].axis, contacts)
    if any(link.kind == "rigid" for link in links):
        return rigid
    hinges = [link for link in links if link.kind == "hinge"]
    if hinges:
        point, axis = hinges[0].point, hinges[0].axis
        aligned = all(abs(axis @ hinge.axis) >= PARALLEL for hinge in hinges)
        on_axis = all(
            np.linalg.norm(np.cross(link.point - point, axis)) <= COLLINEAR for link in links
        )
        return replace(hinges[0], contacts=contacts) if aligned and on_axis else rigid
    center = links[0].point
    if all(np.linalg.norm(link.point - center) <= COLLINEAR for link in links):
        return replace(links[0], contacts=contacts)
    return rigid


def _placed(index, occurrence, parts):
    """pyldraw3's placed occurrence, like ``inspect_model`` produces it.

    Bounds come from the 8 corners of the part's local box instead of every
    expanded point, which dominates ``inspect_model``'s time. They only guide
    pyldraw3's search for candidate pairs.
    """
    local = parts.geometry(occurrence.part_code)  # Cached per part by pyldraw3.
    matrix = _rotation(occurrence.matrix)
    low, high = local.bounds.min, local.bounds.max
    corners = [
        Vector(x, y, z)
        for x, y, z in itertools.product((low.x, high.x), (low.y, high.y), (low.z, high.z))
    ]
    return OccurrenceGeometry(
        attribution=OccurrenceAttribution(
            index=index,
            occurrence=occurrence,
            model_path=(),
            reference_path=(),
            source_line_path=(),
            local_step_path=(),
            effective_step_path=(),
            page_path=(),
        ),
        local=local,
        bounds=transformed_bounds(corners, position=occurrence.position, matrix=matrix),
        studs=(),
        connections=tuple(
            _socket(feature).transformed(position=occurrence.position, matrix=matrix)
            for authored in local.connections
            for feature in (authored, *_stud_cavity(authored), *_axle_pin(authored))
        ),
    )


def _rotation(matrix):
    """The nearest rotation (or reflection) to a rounded source matrix.

    Workaround for pyldraw3 1.7.0, remove once it tolerates rounding: authored
    (LDCad) features on a placement more than 1e-6 from orthonormal get zero
    confidence, and rounded rotations in real models routinely are. Real scale
    or shear is kept, and still voids them.
    """
    rows = np.array(matrix.rows, dtype=float)
    u, _, vt = np.linalg.svd(rows)
    nearest = u @ vt
    return Matrix(nearest.tolist()) if np.abs(rows - nearest).max() <= ROUNDING else matrix


def _socket(feature):
    """An LDCad stud socket in pyldraw3's stud convention, same physical extent.

    Workaround for pyldraw3 1.7.0, remove once it reads LDCad sockets: LDCad
    authors a stud and its socket along the same axis, while pyldraw3's strict
    stud check wants the socket axis opposing the stud. pyldraw3 also never
    seats a round stud in LDCad's square sockets (1 x N plates and bricks).
    """
    profile = feature.profile
    if (
        feature.kind is not ConnectionKind.STUD_RECEPTACLE
        or feature.source not in LDCAD
        or not isinstance(profile, CylindricalProfile)
    ):
        return feature
    sections = tuple(
        replace(section, shape=SectionShape.ROUND)
        if section.shape is SectionShape.SQUARE
        else section
        for section in profile.sections
    )
    return replace(
        feature,
        position=(
            feature.position
            if feature.centered
            else feature.position + feature.axis * feature.length
        ),
        frame=feature.frame * REVERSE,
        profile=replace(profile, sections=sections),
    )


def _stud_cavity(feature):
    """The 4 LDU stud receptacle at a stud-sized LDCad socket's opening, if any.

    Workaround for pyldraw3 1.7.0, remove once it reads such sockets. pyldraw3
    calls only a single 4 LDU long cylinder stud-shaped, and types a socket with
    any axle section as an axle hole. So no stud mates (4) the whole square cavity
    that 1 x 1 bricks and arches author as one socket, ``[secs=S 6 20]`` (87087,
    88292), or (6) a cone tip's opening that continues as an axle hole,
    ``[secs=R 6 6 A 6 6 R 4 16]`` (4589). Whenever the section at the opening is
    stud-sized, a receptacle seats a stud there. The authored feature stays,
    because pins and axles already mate it. Returns an empty or one-feature tuple.
    """
    profile = feature.profile
    if (
        feature.kind not in (ConnectionKind.PIN_HOLE, ConnectionKind.AXLE_HOLE)
        or feature.source not in LDCAD
        or not isinstance(profile, CylindricalProfile)
        or profile.centered
        or not profile.sections
    ):
        return ()
    opening = profile.sections[0]  # Sections run from the opening inward.
    if (
        opening.flexible
        or opening.shape is SectionShape.AXLE
        or abs(opening.radius - STUD_RADIUS) > 0.25
        or opening.length < STUD_LENGTH
    ):
        return ()
    section = replace(opening, length=STUD_LENGTH)
    receptacle = replace(
        feature,
        kind=ConnectionKind.STUD_RECEPTACLE,
        profile=replace(profile, sections=(section,), caps=CylindricalCaps.ONE),
    )
    return (receptacle,)


def _axle_pin(feature):
    """The round pin an axle also is, so that it turns in a round hole.

    Workaround for pyldraw3 1.7.0, remove once it pairs axles with round holes:
    its kind table mates an axle only with an axle hole and a pin only with a
    pin hole. Yet an axle through the round hole of a Technic brick or beam
    (3700, 3702) is Technic's ordinary bearing, and it turns. LDCad authors
    both at radius 6 (``secs=A 6 160`` for 3707, ``R 6`` holes). The axle itself
    stays for axle holes. Returns an empty or one-feature tuple.
    """
    profile = feature.profile
    if feature.kind is not ConnectionKind.AXLE or not isinstance(profile, CylindricalProfile):
        return ()
    sections = tuple(
        replace(section, shape=SectionShape.ROUND)
        if section.shape is SectionShape.AXLE
        else section
        for section in profile.sections
    )
    pin = replace(
        feature,
        kind=ConnectionKind.PIN,
        profile=replace(profile, sections=sections),
        freedoms=feature.freedoms | {ConnectionFreedom.ROTATE},
    )
    return (pin,)
