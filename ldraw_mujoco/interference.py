"""Interpenetrating parts: how deep each placed part's surface lies inside another.

A static check of the exact LDraw surfaces, before and without physics. Collision
hulls fill cavities and leaves, so MuJoCo contacts cannot tell parts that really
interpenetrate from parts that merely sit close. Here every placed part keeps its
whole triangle surface, studs included.

For each pair of parts whose bounds overlap, points sampled on one part's surface
inside the overlap are measured against the other part with libigl's signed
distance. Its sign comes from the generalized winding number, which tolerates the
open, non-manifold meshes LDraw parts are made of. The deepest point gives the
pair's depth. Touching faces have zero depth, and a seated stud lies in its
socket's cavity, outside the solid. Everything is in LDraw world coordinates and
LDU, like the source lines an agent edits.
"""

from __future__ import annotations

from pathlib import Path

import igl
import numpy as np
import trimesh

from .geometry import Document, Surfaces, check_transform, vector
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
    "Inside and outside come from each part's own face orientation (BFC); parts "
    "with inconsistent winding can hide overlaps.",
    "Studs seated in a socket's cavity are outside the solid; a stud buried in a "
    "solid is reported like any other overlap.",
]


def interference(path, *, library=None, sections=None, cache=None, tolerance=TOLERANCE):
    """Pairs of placed parts that interpenetrate deeper than ``tolerance`` LDU.

    Pairs are sorted deepest first. Each names both parts by occurrence ID, source
    line, the ``0 //`` comment above it and its reference.
    """
    if not tolerance >= 0:
        raise ValueError("tolerance must be a non-negative number of LDU")
    parts, _, _ = load_library(library, shadows=[], cache=cache)
    document = Document(Path(path), parts, sections=sections)
    occurrences = document.occurrences()
    surfaces = Surfaces(document)
    meshes = [_placed(document, surfaces, occurrence) for occurrence in occurrences]
    low = np.array([mesh.bounds[0] for mesh in meshes])
    high = np.array([mesh.bounds[1] for mesh in meshes])

    candidates, pairs = _overlapping(low, high), []
    for a, b in candidates:
        box = np.maximum(low[a], low[b]), np.minimum(high[a], high[b])
        depth, point = max(
            _depth(meshes[a], meshes[b], box),
            _depth(meshes[b], meshes[a], box),
            key=lambda found: found[0],
        )
        if depth > tolerance:
            pairs.append(
                {
                    "depth_ldu": round(depth, 2),
                    "deepest_point_ldu": [round(float(x), 2) for x in point],
                    "parts": [_part(document, occurrences[i]) for i in (a, b)],
                }
            )
    pairs.sort(key=lambda pair: -pair["depth_ldu"])
    return {
        "source": str(path),
        "occurrence_count": len(occurrences),
        "candidate_pairs": len(candidates),
        "tolerance_ldu": tolerance,
        "spacing_ldu": SPACING,
        "pairs": pairs,
        "assumptions": ASSUMPTIONS,
    }


def _placed(document, surfaces, occurrence):
    """The occurrence's whole surface in LDraw world coordinates, faces outward."""
    matrix, position = np.array(occurrence.matrix.rows), vector(occurrence.position)
    check_transform(matrix, position, occurrence.reference)
    triangles = surfaces.get(occurrence.reference).triangles @ matrix.T + position
    inverted = sum(step.piece in document.inverted for step in occurrence.path) % 2
    if (np.linalg.det(matrix) < 0) != bool(inverted):
        triangles = triangles[:, ::-1]
    return _soup(triangles)


def _soup(triangles):
    faces = np.arange(3 * len(triangles)).reshape(-1, 3)
    return trimesh.Trimesh(triangles.reshape(-1, 3), faces, process=False)


def _overlapping(low, high):
    """Index pairs ``(a, b)``, ``a < b``, whose bounding boxes overlap: a sweep along x."""
    order = np.argsort(low[:, 0], kind="stable")
    pairs = []
    for position, a in enumerate(order):
        for b in order[position + 1 :]:
            if low[b, 0] >= high[a, 0]:
                break
            if np.all(low[b] < high[a]) and np.all(low[a] < high[b]):
                pairs.append((min(a, b), max(a, b)))
    return sorted(pairs)


def _depth(part, other, box):
    """How deep ``part``'s surface within ``box`` reaches into ``other``, and where."""
    low, high = box
    triangles = part.triangles
    near = np.all((triangles.min(axis=1) <= high) & (triangles.max(axis=1) >= low), axis=1)
    if not near.any():
        return 0.0, None
    local = _soup(triangles[near])
    count = int(min(np.ceil(local.area / SPACING**2), MAX_SAMPLES))
    samples, _ = trimesh.sample.sample_surface(local, max(count, 1), seed=0)
    points = np.vstack([samples, local.vertices])
    points = points[np.all((points >= low) & (points <= high), axis=1)]
    if not len(points):
        return 0.0, None
    distance, *_ = igl.signed_distance(points, other.vertices, other.faces, sign_type=SIGN)
    deepest = int(np.argmin(distance))
    return max(0.0, -float(distance[deepest])), points[deepest]


def _part(document, occurrence):
    return part_summary(document.instances[document.occurrence_id(occurrence)])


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
