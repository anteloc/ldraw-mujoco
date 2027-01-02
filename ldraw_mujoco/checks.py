"""A staged check of an LDraw model: geometry and support first, then physics.

Each stage finds one kind of defect and says how to fix it, by source line:

1. ``interference``: parts that interpenetrate, on their exact surfaces, without
   physics; each pair carries the push that moves its first part out;
2. ``support``: the clusters that confirmed connectors hold together, with every
   placed part its own body (sections never imply attachment); misaligned clusters
   get the move that seats their studs, floating ones their drop distance;
3. ``hold``: whether the attached parts stay still under gravity.

The two static stages always run, because a misplaced part usually causes both a
clash and a loose cluster, and the support stage's move fixes the cause. Physics
runs only when they pass, unless ``all_stages`` asks for it: one misplaced part
makes everything above it fall. ``fixes`` ranks the hints across stages.

Hold is strict here: the model starts on the ground, like every import, and nothing
settles unjudged, so a part that falls at once is named. With hold's usual 0.2 s
settle window, an unattached overhanging plate falls and comes to rest unjudged; the
attached baobab moves at most 0.11 mm in 5 s either way.
"""

from __future__ import annotations

import json
from pathlib import Path

from .importer import import_ldraw
from .interference import TOLERANCE, interference, part_summary
from .library import shadow_sources
from .simulation import hold
from .support import support


def check(
    path,
    *,
    library=None,
    shadows=None,
    sections=None,
    cache=None,
    tolerance=TOLERANCE,
    seconds=5.0,
    solver="newton",
    all_stages=False,
    output_dir=None,
    imported=None,
    record=None,
):
    """Run the stages and report each one; see the module docstring.

    ``output_dir`` receives ``check.json`` and, once physics ran, the per-part scene
    (``scene.xml``, ``import.json``). To see the parts a stage names, render the
    source model with their lines highlighted (ldraw-xray). ``imported`` reuses an
    import of ``path`` with the same options, as ``support`` does; ``record`` is
    passed to ``hold``.
    """
    output = Path(output_dir) if output_dir is not None else None
    shadows = shadow_sources(shadows)  # Fail before the first stage, not after it.
    stages = {
        "interference": interference(
            path, library=library, sections=sections, cache=cache, tolerance=tolerance
        )
    }
    imported = imported or import_ldraw(
        path,
        library=library,
        shadows=shadows,
        sections=sections,
        cache=cache,
        solver=solver,
    )
    stages["support"] = support(
        path, library=library, shadows=shadows, sections=sections, cache=cache, imported=imported
    )
    failed = next(
        (
            name
            for name, failing in (
                ("interference", bool(stages["interference"]["pairs"])),
                ("support", not stages["support"]["passed"]),
            )
            if failing
        ),
        None,
    )
    if failed is None or all_stages:
        parts = parts_by_body(imported.report)
        # Strict: see above.
        _, held = hold(imported.model, seconds=seconds, settle=0.0, record=record)
        held["moved_parts"] = [
            parts[body["name"]] | {"displacement_m": body["displacement_m"]}
            for body in held["moved_bodies"]
        ]
        stages["hold"] = held
        if not held["holds"] and failed is None:
            failed = "hold"
        if output is not None:
            output.mkdir(parents=True, exist_ok=True)
            (output / "scene.xml").write_text(imported.spec.to_xml())
            _write(output / "import.json", imported.report)
    report = {"source": str(path), "passed": failed is None, "failed_stage": failed}
    report["fixes"] = _fixes(stages)
    report["stages"] = stages
    if output is not None:
        output.mkdir(parents=True, exist_ok=True)
        _write(output / "check.json", report)
    return report


def _fixes(stages):
    """Hints across stages, the likeliest causes first.

    Every hint names the line to edit and ``move_ldu``, the change to that line's
    position in its own coordinates. Identical hints from the instances of a
    repeated submodel merge into one, counted in ``instances``; ``placed_at`` lists
    those instances' placement lines. When one line needs different moves in
    different instances, the placements, not the line, are off. Support moves come
    first: seating a misplaced cluster also clears the clashes it causes. Then
    drops for floating clusters, then one push per remaining clashing line, on the
    part in the most pairs.
    """
    merged, covered = {}, set()
    for cluster in stages["support"]["clusters"]:
        action = {"misaligned": "move", "floating": "drop"}.get(cluster["status"])
        if action is None:
            continue
        covered.update(cluster["lines"])
        edit = cluster["edit"]
        key = (action, edit["section"], edit["line"], tuple(cluster["move_ldu"]))
        if key not in merged:
            evidence = ("seats", "seat_on") if action == "move" else ("drop_ldu", "onto")
            merged[key] = {
                "action": action,
                "edit": edit,
                "move_ldu": cluster["move_ldu"],
                "size": cluster["size"],
                "instances": 0,
                "placed_at": [],
            } | {name: cluster[name] for name in evidence}
        merged[key]["instances"] += 1
        if cluster["placed_at"] is not None:
            merged[key]["placed_at"].append(cluster["placed_at"])
    involved = {(e["section"], e["line"]): e["pairs"] for e in stages["interference"]["lines"]}
    for pair in stages["interference"]["pairs"]:
        first, second = pair["parts"]
        if first["line"] in covered or second["line"] in covered:
            continue
        culprit = max((first, second), key=lambda p: involved[(p["section"], p["line"])])
        key = ("push", culprit["section"], culprit["line"], tuple(culprit["push_ldu"]))
        if key not in merged:
            edit = {
                name: culprit[name] for name in ("id", "section", "line", "comment", "reference")
            }
            merged[key] = {
                "action": "push",
                "edit": edit,
                "move_ldu": culprit["push_ldu"],
                "depth_ldu": pair["depth_ldu"],
                "instances": 0,
            }
        merged[key]["instances"] += 1
    order = {"move": 0, "drop": 1, "push": 2}
    return sorted(
        merged.values(),
        key=lambda fix: (
            order[fix["action"]],
            -fix["instances"],
            -fix.get("seats", 0),
            -fix.get("size", 0),
            -fix.get("depth_ldu", 0),
        ),
    )


def parts_by_body(report):
    """Each body's part, by body name: with individual parts, one body per part."""
    instances = {instance["id"]: instance for instance in report["instances"]}
    return {body["name"]: part_summary(instances[body["instance_id"]]) for body in report["bodies"]}


def _write(path, report):
    path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
