"""The hold check: does any body move under gravity? Uses MuJoCo's own APIs."""

from __future__ import annotations

import itertools
import math
import time

import mujoco
import numpy as np


def _warnings(data):
    """MuJoCo's warning counters that fired, by warning name."""
    return {
        mujoco.mjtWarning(i).name: int(w.number) for i, w in enumerate(data.warning) if w.number
    }


# Signs of a box's eight corners, used to follow each geom's bounding box.
_CORNERS = np.array(list(itertools.product((-1, 1), repeat=3)))


def _corners(model, data, geoms):
    """World positions of the local bounding-box corners of ``geoms``: (n, 8, 3)."""
    local = model.geom_aabb[geoms, None, :3] + _CORNERS * model.geom_aabb[geoms, None, 3:]
    rotation = data.geom_xmat[geoms].reshape(-1, 3, 3)
    return data.geom_xpos[geoms, None] + local @ rotation.transpose(0, 2, 1)


def _displacement(model, geoms, before, after):
    """Largest corner displacement per body, indexed by body ID."""
    result = np.zeros(model.nbody)
    np.maximum.at(
        result, model.geom_bodyid[geoms], np.linalg.norm(after - before, axis=2).max(axis=1)
    )
    return result


def hold(model, *, seconds=5.0, tolerance=0.002, settle=0.2, data=None, record=None):
    """Check that no body moves more than ``tolerance`` meters for ``seconds``.

    Contacts are soft: a scene first sinks into
    its contacts. The first ``settle`` seconds are reported, not judged. Then,
    every 10 ms of simulated time, each body's movement is the largest
    displacement of any corner of its colliding geoms' bounding boxes. The run
    stops at the first body that moved too far. Returns (MjData, report).

    ``record(data)``, if given, sees the state every 10 ms of simulated time,
    from the import pose through settling to where the check stops; copy what
    it keeps, ``data`` changes in place. Recording does not change the verdict.
    """
    if not (math.isfinite(seconds) and seconds > 0 and math.isfinite(tolerance) and tolerance > 0):
        raise ValueError("seconds and tolerance must be finite and positive")
    if not (math.isfinite(settle) and settle >= 0):
        raise ValueError("settle must be finite and non-negative")
    data = mujoco.MjData(model) if data is None else data
    # Physical shapes: geoms that collide, on bodies that can move.
    geoms = np.flatnonzero(
        (model.geom_bodyid > 0) & ((model.geom_contype | model.geom_conaffinity) > 0)
    )
    timestep = model.opt.timestep
    check = max(1, round(0.01 / timestep))
    wall = time.perf_counter()
    record = record or (lambda data: None)
    mujoco.mj_forward(model, data)
    initial = _corners(model, data, geoms)
    record(data)
    settle_steps = math.ceil(settle / timestep)
    for done in range(0, settle_steps, check):
        mujoco.mj_step(model, data, nstep=min(check, settle_steps - done))
        record(data)
    mujoco.mj_forward(model, data)
    start, held_from = _corners(model, data, geoms), float(data.time)
    settled = _displacement(model, geoms, initial, start)
    moved = np.zeros(model.nbody)
    steps = math.ceil(seconds / timestep)
    for done in range(0, steps, check):
        mujoco.mj_step(model, data, nstep=min(check, steps - done))
        # MuJoCo warns, then resets the state, when a simulation becomes unstable.
        if _warnings(data) or not np.isfinite(data.qpos).all():
            break
        record(data)
        moved = np.maximum(moved, _displacement(model, geoms, start, _corners(model, data, geoms)))
        if moved.max() > tolerance:
            break
    warnings = _warnings(data)
    valid = not warnings and bool(np.isfinite(data.qpos).all())
    if valid:
        mujoco.mj_forward(model, data)  # mj_step leaves positions one step behind qpos.
    movers = np.flatnonzero(moved > tolerance)
    movers = movers[np.argsort(-moved[movers])]
    worst = int(settled.argmax())
    return data, {
        "holds": valid and not len(movers),
        "seconds": seconds,
        "settle_s": settle,
        "tolerance_m": tolerance,
        "held_s": float(data.time) - held_from,
        "wall_s": time.perf_counter() - wall,
        "solver": mujoco.mjtSolver(model.opt.solver).name.removeprefix("mjSOL_").lower(),
        "settle_displacement_m": float(settled[worst]),
        "settle_body": model.body(worst).name if settled[worst] > 0 else None,
        "max_displacement_m": float(moved.max()),
        "moved_bodies": [
            {"name": model.body(i).name, "displacement_m": float(moved[i])} for i in movers
        ],
        "numerically_valid": valid,
        "warnings": warnings,
        "interpretation": "Holds means no body moved more than the tolerance after settling, "
        "under approximate physics: parts stay together only through the imported "
        "attachments (rigid links without clutch limits, joints with uncalibrated friction); "
        "studs alone give no interlock, and contacts are soft. "
        "Falls that end within the settle window are only reported. "
        "Not proof of physical stability.",
    }
