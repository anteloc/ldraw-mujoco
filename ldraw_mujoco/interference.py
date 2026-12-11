"""Interpenetrating parts: how deep each placed part's surface lies inside another.

A static check of the exact LDraw surfaces, before and without physics. Collision
hulls fill cavities and leaves, so MuJoCo contacts cannot tell parts that really
interpenetrate from parts that merely sit close. Here every placed part keeps its
whole triangle surface, studs included.

For each pair of parts whose bounds overlap, points sampled on one part's surface
inside the overlap are measured against the other part with libigl's signed
distance. Its sign comes from the generalized winding number, which tolerates the
open, non-manifold meshes LDraw parts are made of. The deepest point gives the
pair's depth, and the closest point on the other surface gives the push that would
separate them. Touching faces have zero depth, and a seated stud lies in its
socket's cavity, outside the solid. Everything is in LDraw world coordinates and
LDU, like the source lines an agent edits.

Scale: each distinct part shape is meshed once, in its own frame, and samples are
measured in the other part's frame. A sample within ``tolerance`` of the other
part's own bounding box cannot lie deeper than ``tolerance`` inside it, so such
samples (mostly flush faces between stacked parts) are skipped exactly. A pair's
result depends only on the two shapes, their relative pose and the first part's
orientation, so grid-built models, which repeat the same pairs thousands of times,
measure each arrangement once.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import igl
import numpy as np

from .geometry import Document, Surfaces, check_transform, normalized, vector
from .importer import _split_transform
from .library import load_library

# Shallower overlaps are CAD rounding (LDU), like connection matching's tolerance.
TOLERANCE = 0.5
# Distance between surface samples (LDU); depths are good to about half of it.
SPACING = 1.0
# Samples per part and pair, so huge overlaps stay bounded.
MAX_SAMPLES = 100_000
SIGN = igl.SignedDistanceType.SIGNED_DISTANCE_TYPE_FAST_WINDING_NUMBER

ASSUMPTIONS = [
    "Depth is how far one part's surface reaches inside the other part's solid, "
    "measured on samples about 1 LDU apart.",
    "push_ldu moves the first part so that its deepest point reaches the other "
    "part's surface; a hint, not a guaranteed separation. The pair's push_ldu is a "
    "world vector; each part's push_ldu is that part's own move, in the coordinates "
    "of its source line (its section's frame).",
    "Inside and outside come from each part's own face orientation (BFC); parts "
    "with inconsistent winding can hide overlaps.",
    "Studs seated in a socket's cavity are outside the solid; a stud buried in a "
    "solid is reported like any other overlap.",
]


def interference(path, *, library=None, sections=None, cache=None, tolerance=TOLERANCE):
    """Pairs of placed parts that interpenetrate deeper than ``tolerance`` LDU.

    Pairs are sorted deepest first. Each names both parts by occurrence ID, source
    line, the ``0 //`` comment above it and its reference, with the push that would
    move the first part out. ``lines`` ranks the source lines by how many pairs
    they are in, so a line of a repeated submodel appears once.
    """
    if not tolerance >= 0:
        raise ValueError("tolerance must be a non-negative number of LDU")
    scene = Scene(path, library=library, sections=sections, cache=cache)
    candidates, pairs = scene.overlapping(), []
    for a, b in candidates:
        depth, point, push = scene.depth(a, b, tolerance)
        if depth > tolerance:
            # Each part's own push, in the coordinates of its source line.
            parts = [
                scene.part(a) | {"push_ldu": _rounded(scene.to_line(a, push))},
                scene.part(b) | {"push_ldu": _rounded(scene.to_line(b, -np.asarray(push)))},
            ]
            pairs.append(
                {
                    "depth_ldu": round(depth, 2),
                    "deepest_point_ldu": _rounded(point),
                    "push_ldu": _rounded(push),
                    "parts": parts,
                }
            )
    pairs.sort(key=lambda pair: -pair["depth_ldu"])
    return {
        "source": str(path),
        "occurrence_count": len(scene.occurrences),
        "candidate_pairs": len(candidates),
        "tolerance_ldu": tolerance,
        "spacing_ldu": SPACING,
        "pairs": pairs,
        "lines": _lines(pairs),
        "assumptions": ASSUMPTIONS,
    }


@dataclass(frozen=True, eq=False)
class Shape:
    """One part shape in its own frame: a triangle soup for libigl."""

    triangles: np.ndarray  # (n, 3, 3)
    vertices: np.ndarray
    faces: np.ndarray
    low: np.ndarray
    high: np.ndarray


class Scene:
    """Placed parts: one shared shape per distinct part, and each occurrence's frame.

    ``world = rotation @ local + position``, with ``rotation`` orthonormal, so
    distances measured in a part's own frame are world distances. Mirrors and any
    scale or shear are baked into the shape, as the importer bakes them.
    """

    def __init__(self, path, *, library=None, shadows=(), sections=None, cache=None):
        """``shadows=None`` loads the default shadow library, ``()`` none (geometry only)."""
        shadows = None if shadows is None else list(shadows)
        self.parts, _, _ = load_library(library, shadows=shadows, cache=cache)
        self.document = Document(Path(path), self.parts, sections=sections)
        self.occurrences = self.document.occurrences()
        surfaces, shapes = Surfaces(self.document), {}
        self.shapes, self.rotations, self.positions = [], [], []
        for occurrence in self.occurrences:
            matrix, position = np.array(occurrence.matrix.rows), vector(occurrence.position)
            check_transform(matrix, position, occurrence.reference)
            _, bake, _ = _split_transform(matrix)
            inverted = sum(step.piece in self.document.inverted for step in occurrence.path) % 2
            reverse = (np.linalg.det(matrix) < 0) != bool(inverted)
            key = (normalized(occurrence.reference), bake.tobytes(), reverse)
            if key not in shapes:
                triangles = surfaces.get(occurrence.reference).triangles @ bake.T
                shapes[key] = _shape(triangles, reverse)
            self.shapes.append(shapes[key])
            self.rotations.append(matrix @ np.linalg.inv(bake))
            self.positions.append(position)
        corners = [self.world(i, _corners(s.low, s.high)) for i, s in enumerate(self.shapes)]
        self.low = np.array([c.min(axis=0) for c in corners]).reshape(-1, 3)
        self.high = np.array([c.max(axis=0) for c in corners]).reshape(-1, 3)
        self._depths, self._touching, self._trees = {}, {}, {}

    def world(self, i, points):
        return points @ self.rotations[i].T + self.positions[i]

    def local(self, i, points):
        return (points - self.positions[i]) @ self.rotations[i]

    def frame(self, i, depth):
        """The linear part of the first ``depth`` placements on occurrence ``i``'s path.

        A source line's coordinates live in the frame of the placements above it:
        a move ``m`` in the world is ``inverse(frame) @ m`` on that line.
        """
        frame = np.eye(3)
        for step in self.occurrences[i].path[:depth]:
            frame = frame @ np.array(step.piece.matrix.rows)
        return frame

    def to_line(self, i, move, depth=None):
        """A world move as a change to the source line of occurrence ``i`` (or its ancestor)."""
        path = self.occurrences[i].path
        depth = len(path) - 1 if depth is None else depth
        return np.linalg.solve(self.frame(i, depth), np.asarray(move, dtype=float))

    def instance(self, i):
        return self.document.instances[self.document.occurrence_id(self.occurrences[i])]

    def part(self, i):
        return part_summary(self.instance(i))

    def overlapping(self, margin=0.0):
        """Index pairs ``(a, b)``, ``a < b``, whose bounds overlap, grown by ``margin``."""
        low, high = self.low - margin, self.high + margin
        order = np.argsort(low[:, 0], kind="stable")
        starts = low[order, 0]
        pairs = []
        for position, a in enumerate(order):
            end = np.searchsorted(starts, high[a, 0], side="left")
            others = order[position + 1 : end]
            if not len(others):
                continue
            hit = np.all(low[others] < high[a], axis=1) & np.all(low[a] < high[others], axis=1)
            pairs.extend((int(min(a, b)), int(max(a, b))) for b in others[hit])
        return sorted(pairs)

    def depth(self, a, b, tolerance=TOLERANCE):
        """``(depth, deepest point, push for a)``: the deeper of a in b and b in a."""
        key = (*self._pose(a, b), tolerance)
        if key not in self._depths:
            self._depths[key] = self._measure(a, b, tolerance)
        depth, point, push = self._depths[key]
        # The cached point is in a's frame; the push is a world vector.
        return depth, None if point is None else self.world(a, point[None])[0], push

    def _pose(self, a, b):
        """What a pair's geometry depends on: shapes, a's orientation, b relative to a."""
        relative = self.rotations[a].T @ self.rotations[b]
        offset = self.local(a, self.positions[b][None])[0]
        return (
            id(self.shapes[a]),
            id(self.shapes[b]),
            np.round(self.rotations[a], 6).tobytes(),
            np.round(relative, 6).tobytes(),
            np.round(offset, 4).tobytes(),
        )

    def touching(self, a, b, tolerance=TOLERANCE):
        """Whether the two surfaces come within ``tolerance`` of each other."""
        key = (*self._pose(a, b), tolerance)
        if key not in self._touching:
            self._touching[key] = self._near(a, b, tolerance) or self._near(b, a, tolerance)
        return self._touching[key]

    def _near(self, part, other, tolerance):
        grow = np.array([tolerance] * 3)
        box = (
            np.maximum(self.low[part], self.low[other] - grow),
            np.minimum(self.high[part], self.high[other] + grow),
        )
        if np.any(box[0] > box[1]):
            return False
        points = self.samples(part, box)
        shape = self.shapes[other]
        local = self.local(other, points)
        keep = np.all((local >= shape.low - tolerance) & (local <= shape.high + tolerance), axis=1)
        if not keep.any():
            return False
        distance, *_ = igl.signed_distance(local[keep], shape.vertices, shape.faces, sign_type=SIGN)
        return bool(np.abs(distance).min() <= tolerance)

    def ray_down(self, i, origins):
        """Shortest distance straight down (+Y) from ``origins`` to part ``i``, or None."""
        shape = self.shapes[i]
        tree = self._trees.get(id(shape))
        if tree is None:
            tree = self._trees[id(shape)] = igl.AABB()
            tree.init(shape.vertices, shape.faces)
        local = self.local(i, origins)
        direction = np.tile(self.rotations[i].T @ np.array([0.0, 1.0, 0.0]), (len(local), 1))
        _, distance, _ = tree.intersect_ray_first(shape.vertices, shape.faces, local, direction)
        distance = distance[(distance >= 0) & np.isfinite(distance)]
        return float(distance.min()) if len(distance) else None

    def _measure(self, a, b, tolerance):
        box = np.maximum(self.low[a], self.low[b]), np.minimum(self.high[a], self.high[b])
        depth, point, push = self._inside(a, b, box, tolerance)
        deeper, point_b, push_b = self._inside(b, a, box, tolerance)
        if deeper > depth:
            # b's surface inside a: moving a against b's push separates them.
            depth, point, push = deeper, point_b, -push_b
        return depth, None if point is None else self.local(a, point[None])[0], push

    def samples(self, i, box=None):
        """World points about ``SPACING`` apart on part ``i``, near ``box`` if given."""
        triangles = self.shapes[i].triangles
        if box is not None:
            corners = self.local(i, _corners(*box))
            low, high = corners.min(axis=0), corners.max(axis=0)
            near = np.all((triangles.min(axis=1) <= high) & (triangles.max(axis=1) >= low), axis=1)
            triangles = triangles[near]
        if not len(triangles):
            return np.empty((0, 3))
        return self.world(i, np.vstack([_sample(triangles), triangles.reshape(-1, 3)]))

    def _inside(self, part, other, box, tolerance):
        """How deep ``part``'s surface within ``box`` reaches into ``other``."""
        points = self.samples(part, box)
        points = points[np.all((points >= box[0]) & (points <= box[1]), axis=1)]
        shape = self.shapes[other]
        local = self.local(other, points)
        # Deeper than tolerance needs more than tolerance to the other's own box.
        keep = np.all((local > shape.low + tolerance) & (local < shape.high - tolerance), axis=1)
        if not keep.any():
            return 0.0, None, None
        local, points = local[keep], points[keep]
        distance, _, closest, _ = igl.signed_distance(
            local, shape.vertices, shape.faces, sign_type=SIGN
        )
        deepest = int(np.argmin(distance))
        if distance[deepest] >= 0:
            return 0.0, None, None
        push = self.rotations[other] @ (closest[deepest] - local[deepest])
        return -float(distance[deepest]), points[deepest], push


def _shape(triangles, reverse):
    if reverse:
        triangles = triangles[:, ::-1]
    triangles = np.ascontiguousarray(triangles, dtype=float)
    vertices = triangles.reshape(-1, 3)
    faces = np.arange(len(vertices), dtype=np.int64).reshape(-1, 3)
    return Shape(triangles, vertices, faces, vertices.min(axis=0), vertices.max(axis=0))


def _corners(low, high):
    return np.array(
        [[x, y, z] for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])]
    )


def _sample(triangles, seed=0):
    """Area-weighted random points on triangles, about ``SPACING`` apart."""
    edge1, edge2 = triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]
    areas = 0.5 * np.linalg.norm(np.cross(edge1, edge2), axis=1)
    total = areas.sum()
    if total <= 0:
        return np.empty((0, 3))
    count = int(min(max(np.ceil(total / SPACING**2), 1), MAX_SAMPLES))
    rng = np.random.default_rng(seed)
    index = rng.choice(len(triangles), size=count, p=areas / total)
    u, v = rng.random((2, count))
    flip = u + v > 1
    u[flip], v[flip] = 1 - u[flip], 1 - v[flip]
    return triangles[index, 0] + u[:, None] * edge1[index] + v[:, None] * edge2[index]


def _rounded(values):
    return [round(float(x), 2) for x in values]


def _lines(pairs):
    """Source lines by the number of pairs they are in, most first, then deepest."""
    lines = defaultdict(lambda: {"pairs": 0, "max_depth_ldu": 0.0})
    for pair in pairs:
        for part in pair["parts"]:
            key = (part["section"], part["line"], part["comment"], part["reference"])
            entry = lines[key]
            entry["pairs"] += 1
            entry["max_depth_ldu"] = max(entry["max_depth_ldu"], pair["depth_ldu"])
    ranked = [
        {"section": s, "line": line, "comment": c, "reference": r} | entry
        for (s, line, c, r), entry in lines.items()
    ]
    return sorted(
        ranked, key=lambda e: (-e["pairs"], -e["max_depth_ldu"], e["section"], e["line"] or 0)
    )


def part_summary(instance):
    """How reports name a part: occurrence ID, source line, its ``0 //`` comment, reference."""
    comment = instance.get("context_comment")
    return {
        "id": instance["id"],
        "section": instance["section"],
        "line": instance["line"],
        "comment": comment.removeprefix("0 //").strip() if comment else None,
        "reference": instance["reference"],
    }
