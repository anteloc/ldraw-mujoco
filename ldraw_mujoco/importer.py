"""Construct native MjSpec models from grouped LDraw occurrences, attached by their connections.

``import_ldraw`` works in three phases: place every occurrence and register its
meshes (``_place``), link bodies by their mated connectors (``connections.py``),
then build the bodies, parents first (``_build_bodies``). Bodies come last
because a body's parent depends on the connections of all parts.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import mujoco
import numpy as np
from ldraw import ConnectionFeature, ConnectionStatus

from .connections import body_links, forest, mated_contacts, place
from .geometry import BASIS, Document, check_transform, normalized, to_mujoco, vector
from .library import load_library
from .meshes import MeshAssets

# MuJoCo's constraint solvers by their MJCF names. Newton suits most scenes; CG
# scales far better when thousands of touching parts form one contact island.
SOLVERS = {
    "newton": mujoco.mjtSolver.mjSOL_NEWTON,
    "cg": mujoco.mjtSolver.mjSOL_CG,
    "pgs": mujoco.mjtSolver.mjSOL_PGS,
}
# Uncalibrated physical assumptions, the same for every part. To experiment, edit
# the returned spec (spec.option, spec.find_default("collision").geom) or the
# compiled model (geom_friction, dof_frictionloss), then recompile or step.
DENSITY = 1050.0  # kg/m³, ABS.
FRICTION = 0.6  # Sliding friction coefficient.
JOINT_FRICTION = 0.01  # N·m on every hinge and ball joint: holds poses, wheels need a push.
TIMESTEP = 0.001  # s.
# Hull contacts start 0.2 mm before touching. With multiccd, flat mesh faces then
# keep several contact points, so stacked parts rest instead of sinking into each other.
CONTACT_MARGIN = 0.0002
# Hulls of parts held together by connectors that overlap deeper than this at import
# (0.5 LDU, the interference tolerance) fill each other's gaps, like meshing gear teeth:
# such pairs do not collide (see _exclude_hull_overlaps).
HULL_OVERLAP = 0.0002
# Joints of articulated links. A rigid link nests a body without any joint.
JOINTS = {"hinge": mujoco.mjtJoint.mjJNT_HINGE, "ball": mujoco.mjtJoint.mjJNT_BALL}
# Joint friction holds a pose only as a hard constraint. At MuJoCo's default
# impedance (0.9) a loaded hinge creeps (a 12 cm beam's tip: 72 mm in 5 s, and
# 106-1's wheels turned 0.09 rad); at its maximum, 0.9999, 0.07 mm and 10 µrad.
HARD_FRICTION = [0.9999, 0.9999, 0.001, 0.5, 2]
# A source reflection becomes a shared X-mirrored mesh variant plus a proper rotation.
MIRROR_X = np.diag([-1.0, 1.0, 1.0])
# Visual surfaces are massless. Exported XML keeps this only on each geom: MuJoCo
# 3.5 writes neither inertiagrouprange nor a zero mass in a default class.
VISUAL_MASS = {"mass": 0, "density": 0}

ASSUMPTIONS = [
    "Each physical part is its own body; sections never imply attachment: bodies attach "
    "only where pyldraw3 confirms mated connectors.",
    "One convex hull per occurrence, without studs, fills cavities; overlapping hull volumes "
    "are counted separately.",
    "Mated studs, tyres on rims and axles in axle holes attach rigidly and never break (no "
    "clutch limit); a stud without a confirmed mate gives no interlock.",
    "Pins, clips and finger hinges turn about their axis, ball sockets about their center, "
    "against one uncalibrated friction torque; LDCad slide hints are ignored.",
    "A jointed body does not collide with its parent body or the bodies rigidly attached to "
    "it (MuJoCo's parent filter).",
    "Hull contacts use multi-point collision (multiccd) and start within the contact margin.",
    "Parts held together by connectors do not collide where their hulls overlap more than "
    "0.2 mm at import (hulls fill gear teeth and hollows); gears do not mesh.",
    "Mass, inertia and friction are uncalibrated estimates; all parts have the density of ABS.",
]


@dataclass
class ImportedModel:
    """Editable spec, compiled scene, import report and connector features.

    ``connections`` holds each library part's features in its own frame; ``placed``
    each library occurrence with its features placed in the world (LDraw LDU), as
    pyldraw3 matched them (document-local DATs have none and are left out).
    """

    spec: mujoco.MjSpec
    report: dict
    model: mujoco.MjModel
    connections: dict[str, tuple[ConnectionFeature, ...]]
    placed: tuple


@dataclass
class _Placement:
    """Phase 1: every occurrence placed and grouped into a future body with its geoms."""

    # Future bodies by owning instance ID: name, origin, occurrences, add_geom arguments.
    groups: dict = field(default_factory=dict)
    body_of: list = field(default_factory=list)  # Group index of each occurrence.
    occurrences: list = field(default_factory=list)  # Report rows, one per occurrence.
    metadata: dict = field(default_factory=dict)  # Connector coverage per reference.
    connections: dict = field(default_factory=dict)  # Part-local features per library DAT.
    warnings: list = field(default_factory=list)
    low: np.ndarray = field(default_factory=lambda: np.full(3, np.inf))  # Scene bounds (m).
    high: np.ndarray = field(default_factory=lambda: np.full(3, -np.inf))
    dropped_degenerate: int = 0


def inspect_ldraw(path: str | Path) -> dict:
    """List model, submodel and part IDs without building meshes or compiling physics."""
    return Document(path).inventory()


def import_ldraw(
    path: str | Path,
    *,
    library: str | Path | None = None,
    shadows=None,
    cache: str | Path | None = None,
    sections: str | list[str] | None = None,
    solver: str = "newton",
) -> ImportedModel:
    """Import MPD/LDR/DAT geometry; all dimensions exposed here are SI units.

    Every physical part gets its own body, never its primitives. Bodies joined
    by connectors that pyldraw3 confirms as mated are nested: studs, tyres and
    axles in axle holes attach rigidly; pins, clips and finger hinges become
    hinge joints and ball sockets ball joints, held by ``JOINT_FRICTION``. Other bodies are free. ``sections`` accepts unambiguous section names or ``section:id``
    selectors. Repeated sections require the latter (see ``inspect_ldraw``),
    and the name must match the instance. Bare IDs are not accepted. Selection
    preserves full-input IDs, ancestor transforms and colors; overlapping
    selections form a union. ``shadows=[]`` disables external connector
    metadata. ``solver`` is one of ``SOLVERS``; use ``"cg"`` for thousands of
    touching individual parts. The returned spec is compiled once into
    ``result.model``. Recompile after editing the spec.
    """
    path = Path(path).resolve()
    if solver not in SOLVERS:
        raise ValueError(f"Invalid solver: {solver!r}; use one of {', '.join(SOLVERS)}")
    parts, library_root, shadow_paths = load_library(library, shadows, cache)
    document = Document(path, parts, sections=sections)
    occurrences = document.occurrences()
    if not occurrences:
        raise ValueError(f"No physical part occurrences in {path}")
    spec = _new_spec(path.stem, solver=solver)

    # 1. Place every occurrence and register its meshes.
    placed = _place(spec, parts, document, occurrences)
    # 2. Link bodies where pyldraw3 confirms mated connectors (see connections.py).
    # Document-local DATs have no library connectors.
    connectors = place(parts, occurrences, skip=document.models.keys())
    contacts = mated_contacts(connectors, len(occurrences))
    bodies = list(placed.groups.values())
    tree, loops = forest(len(bodies), body_links(contacts, placed.body_of))
    # 3. Build bodies, parents first. One shared offset puts the lowest point on the ground.
    offset = np.array([0.0, 0.0, -placed.low[2]])
    _build_bodies(spec, bodies, tree, loops, offset)
    # Compile here to fail before a CLI writes a successful-looking artifact.
    model = _compile(spec)
    excluded = _exclude_hull_overlaps(spec, model, bodies, tree)
    if excluded:
        model = _compile(spec)

    ids = [o["id"] for o in placed.occurrences]
    unlinked = _unlinked(contacts, ids)
    warnings = placed.warnings
    if unlinked:
        warnings.append(
            {
                "code": "unlinked_parts",
                "message": f"{len(unlinked)} of {len(ids)} parts have no confirmed connection "
                "and are free bodies; parts held only by undetected connections fall.",
            }
        )
    warnings.extend(
        {
            "code": "embedded_dat_alias",
            "reference": reference,
            "resolved_reference": target,
            "message": "Missing exact reference resolved to a unique prefixed document-local DAT",
        }
        for reference, target in document.reference_aliases.items()
    )
    body_names = {g["instance_id"]: g["name"] for g in bodies}
    body_names.update({o["id"]: o["body"] for o in placed.occurrences})
    report = {
        "source": str(path),
        "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "reference_aliases": document.reference_aliases,
        "geometry_dependencies": {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(document.files)
        },
        "source_attribution": [
            {"section": m.name, "author": m.author, "license": m.license}
            for m in dict.fromkeys(document.models.values())
        ],
        "versions": {
            p: importlib.metadata.version(p) for p in ("pyldraw3", "trimesh", "numpy")
        }
        | {"mujoco": mujoco.__version__},  # Installed as the mujoco-core distribution.
        "library": str(library_root),
        "shadows": shadow_paths,
        "selected_instances": document.selected_ids,
        "available_sections": document.available_sections,
        "instances": [
            {**node, "body": body_names.get(node["id"])}
            for node in document.instances.values()
            if document.included(node["id"])
        ],
        "occurrence_count": len(occurrences),
        "unique_parts": len({normalized(o.reference) for o in occurrences}),
        "nq": model.nq,
        "nv": model.nv,
        "nbody": model.nbody,
        "nmesh": model.nmesh,
        "options": {
            "density_kg_m3": DENSITY,
            "sliding_friction": FRICTION,
            "joint_friction_n_m": JOINT_FRICTION,
            "timestep_s": TIMESTEP,
            "solver": solver,
            "contact_margin_m": CONTACT_MARGIN,
        },
        "coordinate_mapping": "0.0004 * (x, z, -y)",
        "source_bounds_m": [placed.low.tolist(), placed.high.tolist()],
        "scene_offset_m": offset.tolist(),
        "bodies": _body_report(model, bodies, offset),
        "links": [
            _link_report(link, "tree", bodies[parent], bodies[index], ids, offset)
            for index, parent, link in tree
            if parent is not None
        ]
        + [_link_report(link, "loop", bodies[a], bodies[b], ids, offset) for a, b, link in loops],
        "connections": _connection_summary(contacts, unlinked),
        "excluded_hull_overlaps": excluded,
        "occurrences": placed.occurrences,
        "connection_metadata": placed.metadata,
        "warnings": warnings,
        "dropped_degenerate_faces": placed.dropped_degenerate,
        "assumptions": ASSUMPTIONS,
    }
    return ImportedModel(spec, report, model, placed.connections, connectors)


def _new_spec(name, *, solver):
    """An empty scene: options, ground, light, and default classes for part geoms.

    The ``collision`` class holds every physical assumption of a part's hull
    (group 3, the only source of mass and inertia); the ``visual`` class makes
    detailed surfaces contact-free (group 0).
    """
    spec = mujoco.MjSpec()
    spec.modelname = _name(name)
    spec.compiler.degree = False
    spec.compiler.inertiagrouprange = [3, 3]  # Only collision hulls contribute inertia.
    spec.option.timestep = TIMESTEP
    spec.option.gravity = [0, 0, -9.81]
    spec.option.solver = SOLVERS[solver]
    spec.option.enableflags |= int(mujoco.mjtEnableBit.mjENBL_ENERGY)
    # Multi-point convex contacts (multiccd), MuJoCo's default since 3.8, stay on: one
    # point per mesh pair cannot hold a stack.
    sliding = [FRICTION, 0.005, 0.0001]

    collision = spec.add_default("collision", spec.default).geom
    collision.type = mujoco.mjtGeom.mjGEOM_MESH
    collision.group = 3
    collision.density = DENSITY
    collision.friction = sliding
    collision.condim = 3
    collision.margin = CONTACT_MARGIN
    visual = spec.add_default("visual", spec.default).geom
    visual.type = mujoco.mjtGeom.mjGEOM_MESH
    visual.group = 0
    visual.contype = 0
    visual.conaffinity = 0  # Zero mass stays on each visual geom: see VISUAL_MASS.

    spec.worldbody.add_geom(
        name="ground",
        type=mujoco.mjtGeom.mjGEOM_PLANE,
        size=[0.5, 0.5, 0.01],
        rgba=[0.24, 0.27, 0.31, 1],
        friction=sliding,
        condim=3,
    )
    spec.worldbody.add_light(name="key_light", pos=[0.2, -0.3, 0.6], dir=[-0.2, 0.3, -0.6])
    return spec


def _place(spec, parts, document, occurrences):
    """Phase 1: register each occurrence's meshes and describe its geoms in its future body."""
    placed = _Placement()
    assets = MeshAssets(spec, document)
    collision, visual = spec.find_default("collision"), spec.find_default("visual")
    palette = {}
    for index, occ in enumerate(occurrences):
        instance_id = document.occurrence_id(occ)
        reference = normalized(occ.reference)
        matrix, position = np.array(occ.matrix.rows), vector(occ.position)
        check_transform(matrix, position, occ.reference)
        rotation, bake, error = _split_transform(matrix)
        if error > 1e-5:
            placed.warnings.append(
                {
                    "code": "affine_placement",
                    "occurrence": index,
                    "instance_id": instance_id,
                    "orthogonality_error": error,
                    "message": "Source scale/shear baked into visual and collision vertices",
                }
            )
        inverted = sum(p.piece in document.inverted for p in occ.path) % 2
        reverse = (np.linalg.det(matrix) < 0) != bool(inverted)
        meshes = assets.get(reference, bake, reverse)
        quat = np.empty(4)
        mujoco.mju_mat2Quat(quat, rotation.ravel())
        position_m = to_mujoco(position)
        vertices = meshes.bounds_points @ rotation.T + position_m
        bounds = np.array([vertices.min(axis=0), vertices.max(axis=0)])
        placed.low = np.minimum(placed.low, bounds[0])
        placed.high = np.maximum(placed.high, bounds[1])

        key = instance_id  # One body per physical part.
        if key not in placed.groups:
            label = document.instances[key]["reference"]
            placed.groups[key] = {
                "index": len(placed.groups),
                "name": f"body_{key.replace('/', '_')}_{_name(label)}",
                "instance_id": key,
                "source": label,
                "origin": position_m,
                "occurrences": [],
                "geoms": [],
            }
        group = placed.groups[key]
        group["occurrences"].append(index)
        placed.body_of.append(group["index"])

        pose = {"pos": position_m - group["origin"], "quat": quat}
        prefix = f"part_{instance_id.replace('/', '_')}_{_name(occ.part_code)}"
        geoms = [
            {"name": prefix + "_collision", "meshname": meshes.collision, "default": collision}
        ]
        for number, (meshname, face_colour) in enumerate(meshes.visuals[reverse]):
            colour = occ.colour if face_colour.code == 16 else face_colour
            geoms.append(
                {
                    "name": f"{prefix}_visual_{number}",
                    "meshname": meshname,
                    "rgba": _rgba(parts, colour, palette, placed.warnings, occ.reference),
                    "default": visual,
                    **VISUAL_MASS,
                }
            )
        group["geoms"].extend({**geom, **pose} for geom in geoms)

        if reference not in placed.metadata:
            if reference in document.models:
                placed.metadata[reference] = {
                    "coverage": "not_queried",
                    "reason": "document-local part",
                }
            else:
                features, placed.metadata[reference] = _library_connections(parts, occ)
                placed.connections[reference] = features
        placed.occurrences.append(
            {
                "index": index,
                "id": instance_id,
                "parent_id": document.instances[instance_id]["parent_id"],
                "reference": occ.reference,
                "body": group["name"],
                "colour": occ.colour.code if occ.colour.code is not None else occ.colour.rgb,
                "source_path": [
                    {"section": p.model.name, "line": p.source_line, "reference": p.piece.reference}
                    for p in occ.path
                ],
                "matrix_ldraw": occ.matrix.rows,
                "position_ldu": position.tolist(),
                "bounds_m": bounds.tolist(),
                "collision_geom": geoms[0]["name"],
                "visual_geoms": [geom["name"] for geom in geoms[1:]],
                "estimated_mass_kg": meshes.volume * DENSITY,
            }
        )
    placed.dropped_degenerate = assets.surfaces.dropped_degenerate
    return placed


def _build_bodies(spec, bodies, tree, loops, offset):
    """Phase 3: add bodies parents first, with their joints and geoms, then loop constraints.

    Every body keeps the world orientation, so a child's frame is its parent's
    frame shifted to the child's origin.
    """
    for index, parent, link in tree:
        group = bodies[index]
        if parent is None:
            body = spec.worldbody.add_body(name=group["name"], pos=group["origin"] + offset)
            body.add_freejoint(name=group["name"] + "_free")
        else:
            above = bodies[parent]
            body = above["body"].add_body(name=group["name"], pos=group["origin"] - above["origin"])
            if link.kind in JOINTS:
                body.add_joint(
                    name=f"{group['name']}_{link.kind}",
                    type=JOINTS[link.kind],
                    pos=to_mujoco(link.point) - group["origin"],
                    axis=BASIS @ link.axis,
                    frictionloss=JOINT_FRICTION,
                    solimp_friction=HARD_FRICTION,
                )
        group.update(body=body, parent=parent, link=link)
        for geom in group["geoms"]:
            body.add_geom(**geom)
    for number, (a, b, link) in enumerate(loops):
        # A joint that closes a loop pins both bodies together at its anchor.
        first, second = bodies[a], bodies[b]
        spec.add_equality(
            name=f"loop_{number}",
            type=mujoco.mjtEq.mjEQ_CONNECT,
            objtype=mujoco.mjtObj.mjOBJ_BODY,
            name1=first["name"],
            name2=second["name"],
            # The anchor in the first body's frame; the rest of mjNEQDATA (12) unused.
            data=[*(to_mujoco(link.point) - first["origin"]), *[0.0] * (mujoco.mjNEQDATA - 3)],
        )
        spec.add_exclude(bodyname1=first["name"], bodyname2=second["name"])


def _exclude_hull_overlaps(spec, model, bodies, tree):
    """Stop parts held together by connectors from colliding where their hulls overlap.

    A convex hull fills gear teeth and hollows, so two meshing gears' hulls overlap
    by millimetres while their parts do not touch (the interference stage measures
    the exact surfaces). Contacts would push them apart, turning hinged shafts. Pairs
    in one connected cluster (one body tree) whose hulls overlap deeper than
    ``HULL_OVERLAP`` at import are excluded; loose parts keep their contacts, which
    may be their only support. Rigidly attached and parent-child pairs never collide
    anyway. Gear teeth do not mesh either way: load-bearing gear trains are held by
    joint friction alone. Returns the excluded pairs.
    """
    root = {}
    for index, parent, _ in tree:  # Parents first.
        root[index] = index if parent is None else root[parent]
    body_index = {group["name"]: k for k, group in enumerate(bodies)}
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    deepest = {}
    for contact in data.contact:
        a, b = (model.body(int(model.geom_bodyid[geom])).name for geom in contact.geom)
        if a not in body_index or b not in body_index or contact.dist >= -HULL_OVERLAP:
            continue
        if root[body_index[a]] == root[body_index[b]]:
            pair = tuple(sorted((a, b)))
            deepest[pair] = max(deepest.get(pair, 0.0), -float(contact.dist))
    excluded = []
    for (a, b), depth in sorted(deepest.items()):
        spec.add_exclude(bodyname1=a, bodyname2=b)
        parts = [bodies[body_index[name]]["instance_id"] for name in (a, b)]
        excluded.append({"bodies": [a, b], "parts": parts, "depth_m": round(depth, 6)})
    return excluded


def _compile(spec):
    """Compile, giving MuJoCo's broadphase room when the default arena lacks it.

    MuJoCo guesses the size of mjData's arena from the degrees of freedom, but
    its broadphase puts two int buffers per pair of bodies on the arena stack,
    and a stack overflow is fatal. Attachment leaves many bodies with few DoFs:
    2,760 attached parts (nv 78) needed 31 MB of a 19 MB arena. The arena is
    therefore at least twice that need, MuJoCo's 50 % worst-case use target.
    The size is saved in the XML as ``<size memory=...>``.
    """
    model = spec.compile()
    pairs = (model.nbody - 1) * (model.nbody - 2) // 2  # Pairs of non-world bodies.
    broadphase = 8 * pairs
    if 2 * broadphase > model.narena:
        spec.memory = 2 * broadphase
        model = spec.compile()
    return model


def _name(text):
    return re.sub(r"[^a-zA-Z0-9_]+", "_", text).strip("_")[:60] or "model"


def _split_transform(matrix):
    """Split an LDraw matrix into a MuJoCo geom rotation and the part-local mesh bake.

    A quaternion carries only a proper rotation. A reflection is baked as the
    shared X-mirror; any other non-orthogonal matrix, even a slightly distorted
    one, is baked in full. Only floating-point roundoff counts as orthogonal.
    Returns ``(rotation, bake, orthogonality_error)``.
    """
    error = float(np.max(np.abs(matrix.T @ matrix - np.eye(3))))
    if error > 1e-14:
        return np.eye(3), matrix, error
    bake = MIRROR_X if np.linalg.det(matrix) < 0 else np.eye(3)
    return BASIS @ (matrix @ bake) @ BASIS.T, bake, error


def _rgba(parts, colour, palette, warnings, reference):
    """RGBA in [0, 1] from the library's colour table, resolved once per colour."""
    if colour not in palette:
        if colour.code == 16:
            warnings.append(
                {"code": "root_colour", "message": "Unresolved root color 16 uses color 7"}
            )
        resolved = parts.resolve_colour(7 if colour.code == 16 else colour)
        if resolved.rgb is None:
            raise ValueError(f"No RGB value for color {colour.code} in {reference}")
        rgb = (channel / 255 for channel in bytes.fromhex(resolved.rgb[1:]))
        palette[colour] = (*rgb, resolved.swatch_alpha / 255)
    return palette[colour]


def _library_connections(parts, occ):
    evidence = parts.geometry(occ.part_code)
    diagnostics = [d.to_dict() for d in evidence.diagnostics]
    errors = [
        d
        for d in diagnostics
        if not (d["severity"] == "warning" and d["code"].startswith("connection."))
    ]
    if errors:
        raise ValueError(f"Incomplete geometry for {occ.reference}: {errors}")
    report = evidence.connection_metadata
    return evidence.connections, {
        "feature_count": len(evidence.connections),
        "coverage": str(report.coverage) if report else "none",
        "source_count": report.source_count if report else 0,
        "recognized_record_count": report.recognized_record_count if report else 0,
        "diagnostics": diagnostics,
    }


def _unlinked(contacts, ids):
    """Occurrence IDs without any confirmed connection."""
    linked = {
        i
        for c in contacts
        if c.status is ConnectionStatus.CONFIRMED
        for i in (c.first_occurrence.index, c.second_occurrence.index)
    }
    return [ident for index, ident in enumerate(ids) if index not in linked]


def _body_report(model, bodies, offset):
    report = []
    for group in bodies:
        body = model.body(group["name"])
        report.append(
            {
                "name": group["name"],
                "instance_id": group["instance_id"],
                "source": group["source"],
                "parent": None if group["parent"] is None else bodies[group["parent"]]["name"],
                "joint": "free" if group["link"] is None else group["link"].kind,
                "occurrence_count": len(group["occurrences"]),
                "initial_position_m": (group["origin"] + offset).tolist(),
                "estimated_mass_kg": float(body.mass[0]),
                "inertia_kg_m2": body.inertia.tolist(),
            }
        )
    return report


def _link_report(link, constraint, first, second, ids, offset):
    pairs = {
        tuple(sorted((ids[c.first_occurrence.index], ids[c.second_occurrence.index])))
        for c in link.contacts
    }
    return {
        "bodies": [first["name"], second["name"]],
        "constraint": constraint,
        "kind": link.kind,
        "anchor_m": (to_mujoco(link.point) + offset).tolist(),
        "axis": (BASIS @ link.axis).tolist() if link.kind == "hinge" else None,
        "contact_count": len(link.contacts),
        "parts": [list(pair) for pair in sorted(pairs)],
    }


def _connection_summary(contacts, unlinked):
    confirmed = [c for c in contacts if c.status is ConnectionStatus.CONFIRMED]
    return {
        "contacts": dict(Counter(c.status.value for c in contacts)),
        "kinds": dict(Counter("/".join(sorted((c.first.kind, c.second.kind))) for c in confirmed)),
        "unlinked_parts": unlinked,
    }
