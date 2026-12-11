"""A staged check of an LDraw model: geometry first, then attachment, then physics.

Each stage finds one kind of defect and names the source lines to fix:

1. ``interference``: parts that interpenetrate, on their exact surfaces, without physics;
2. ``attachment``: the rigid clusters that confirmed connectors form, with every placed
   part its own body (sections never imply attachment);
3. ``hold``: whether the attached parts stay still under gravity.

The check stops at the first failing stage, because one misplaced part makes every
later stage noisy, unless ``all_stages`` asks for all of them. Attachment never fails
by itself: a loose part may rest where it is, and hold decides.

Hold is strict here: the model starts on the ground (no clearance drop) and nothing
settles unjudged, so a part that falls at once is named. With hold's usual 0.2 s
settle window, an unattached overhanging plate falls and comes to rest unjudged; the
attached baobab moves at most 0.11 mm in 5 s either way.
"""

from __future__ import annotations

import json
from pathlib import Path

from .importer import import_ldraw
from .interference import TOLERANCE, interference, part_summary
from .simulation import hold, snapshot


def check(
    path,
    *,
    library=None,
    shadows=None,
    sections=None,
    cache=None,
    tolerance=TOLERANCE,
    seconds=5.0,
    settle=0.0,
    clearance=0.0,
    hold_tolerance=0.002,
    solver="newton",
    all_stages=False,
    output_dir=None,
):
    """Run the stages in order and report each one; see the module docstring.

    ``output_dir`` receives ``check.json`` and, once physics ran, the per-part scene
    (``scene.xml``, ``import.json``) and its final pose after hold (``hold.png``).
    """
    output = Path(output_dir) if output_dir is not None else None
    stages = {
        "interference": interference(
            path, library=library, sections=sections, cache=cache, tolerance=tolerance
        )
    }
    failed = "interference" if stages["interference"]["pairs"] else None
    if failed is None or all_stages:
        imported = import_ldraw(
            path,
            library=library,
            shadows=shadows,
            sections=sections,
            cache=cache,
            individual_parts=True,
            clearance=clearance,
            solver=solver,
        )
        parts = _parts(imported.report)
        stages["attachment"] = {"clusters": _clusters(imported.report["bodies"], parts)}
        data, held = hold(imported.model, seconds=seconds, tolerance=hold_tolerance, settle=settle)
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
            snapshot(imported.model, data, output / "hold.png")
    report = {"source": str(path), "passed": failed is None, "failed_stage": failed}
    report["stages"] = stages
    if output is not None:
        _write(output / "check.json", report)
    return report


def _parts(report):
    """Each body's part, by body name: with individual parts, one body per part."""
    instances = {instance["id"]: instance for instance in report["instances"]}
    return {body["name"]: part_summary(instances[body["instance_id"]]) for body in report["bodies"]}


def _clusters(bodies, parts):
    """Rigid clusters and jointed trees, one per free root body, largest first."""
    parent = {body["name"]: body["parent"] for body in bodies}

    def root(name):
        while parent[name] is not None:
            name = parent[name]
        return name

    members = {}
    for name in parent:
        members.setdefault(root(name), []).append(name)
    clusters = [
        {
            "root": parts[name],
            "size": len(names),
            "lines": sorted(parts[n]["line"] for n in names if parts[n]["line"] is not None),
        }
        for name, names in members.items()
    ]
    return sorted(clusters, key=lambda cluster: -cluster["size"])


def _write(path, report):
    path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
