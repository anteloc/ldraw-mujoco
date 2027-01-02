import mujoco
import numpy as np
import pytest

from ldraw_mujoco import import_ldraw
from ldraw_mujoco.simulation import hold

PLACEMENT = "1 4 0 0 0 1 0 0 0 1 0 0 0 1 cube.dat\n"


def lifted(model, height=0.1):
    """State with the single free body raised ``height`` meters above the ground."""
    data = mujoco.MjData(model)
    data.qpos[2] += height
    return data


def tilted_tall_box():
    """An 8 cm tall box standing on one edge, tilted 30 degrees, so it must tip over."""
    angle = np.radians(30)
    spec = mujoco.MjSpec()
    spec.option.timestep = 0.001
    spec.worldbody.add_geom(type=mujoco.mjtGeom.mjGEOM_PLANE, size=[1, 1, 0.01])
    body = spec.worldbody.add_body(
        name="tall",
        pos=[0, 0, 0.04 * np.cos(angle) + 0.005 * np.sin(angle) + 0.001],
        quat=[np.cos(angle / 2), 0, np.sin(angle / 2), 0],
    )
    body.add_freejoint()
    body.add_geom(type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.005, 0.005, 0.04], mass=0.01)
    return spec.compile()


def test_gravity_matches_free_fall(build):
    model = build(PLACEMENT).model
    data = lifted(model)
    start_z = data.qpos[2]
    mujoco.mj_step(model, data, nstep=50)
    assert start_z - data.qpos[2] == pytest.approx(0.5 * 9.81 * 0.05**2, abs=0.0003)
    assert data.ncon == 0


def test_higher_friction_reduces_sliding(build):
    distances = []
    for friction in (0.05, 0.9):
        model = build(PLACEMENT).model
        model.geom_friction[:, 0] = friction  # MuJoCo's own model arrays are the knobs.
        data = mujoco.MjData(model)
        data.qvel[0] = 0.2
        mujoco.mj_step(model, data, nstep=500)
        assert data.ncon > 0 and np.isfinite(data.qpos).all()
        distances.append(abs(data.qpos[0]))
    assert distances[0] > 3 * distances[1]


def test_resting_part_holds(build):
    data, report = hold(build(PLACEMENT).model, seconds=0.5)
    assert report["holds"] and report["numerically_valid"]
    assert report["held_s"] == pytest.approx(0.5)
    assert report["moved_bodies"] == [] and report["max_displacement_m"] < 0.0005
    # Settling covers the contact sink.
    assert report["settle_displacement_m"] < 0.002


def test_falling_part_crumbles_fast(build):
    model = build(PLACEMENT).model
    data, report = hold(model, seconds=5, settle=0, data=lifted(model))
    assert not report["holds"] and report["numerically_valid"]
    assert report["held_s"] < 0.05  # Stops at the first check beyond 2 mm, not after 5 s.
    assert [body["name"] for body in report["moved_bodies"]] == [model.body(1).name]
    # With the default settle window, the cube lands before judging starts; the
    # fall stays visible in the report.
    _, landed = hold(model, seconds=0.1, data=lifted(model))
    assert landed["settle_displacement_m"] > 0.09  # Corners also turn on impact.


def test_tipping_body_crumbles():
    data, report = hold(tilted_tall_box(), seconds=1)
    assert not report["holds"]
    assert report["moved_bodies"][0]["name"] == "tall"


def recorder():
    """A ``record`` callback that keeps each frame's time and positions."""
    frames = []

    def record(data):
        frames.append((data.time, data.qpos.copy()))

    record.frames = frames
    return record


def test_hold_records_every_10_ms_from_the_import_pose(build):
    model = build(PLACEMENT).model
    record = recorder()
    _, report = hold(model, seconds=0.3, settle=0.05, record=record)
    times = np.array([time for time, _ in record.frames])
    assert times[0] == 0 and np.allclose(np.diff(times), 0.01)  # Settling included.
    assert times[-1] == pytest.approx(report["settle_s"] + report["held_s"])
    np.testing.assert_array_equal(record.frames[0][1], model.qpos0)


def test_recording_ends_where_a_crumbling_check_stops(build):
    model = build(PLACEMENT).model
    record = recorder()
    data, report = hold(model, seconds=5, settle=0, data=lifted(model), record=record)
    assert not report["holds"]
    time, qpos = record.frames[-1]
    assert time == pytest.approx(report["held_s"])
    np.testing.assert_array_equal(qpos, data.qpos)


@pytest.mark.parametrize("case", ["resting", "falling", "tipping"])
def test_recording_does_not_change_the_verdict(build, case):
    model = tilted_tall_box() if case == "tipping" else build(PLACEMENT).model
    options = {"seconds": 0.5, "settle": 0.0 if case == "falling" else 0.2}

    def run(**extra):
        data = lifted(model) if case == "falling" else None
        _, report = hold(model, data=data, **options, **extra)
        return {key: value for key, value in report.items() if key != "wall_s"}

    assert run(record=recorder()) == run()


@pytest.mark.parametrize(
    "options",
    [
        {"seconds": 0},
        {"tolerance": -0.001},
        {"tolerance": float("nan")},
        {"settle": -1},
        {"settle": float("inf")},
    ],
)
def test_hold_rejects_invalid_arguments(build, options):
    with pytest.raises(ValueError, match="finite"):
        hold(build(PLACEMENT).model, **options)


@pytest.mark.integration
def test_sample_hold_reports_a_verdict(sample):
    data, report = hold(sample.spec.compile(), seconds=1)
    # Preserve the observed outcome, without asserting that the sample holds.
    assert isinstance(report["holds"], bool)
    assert report["numerically_valid"]
    assert np.isfinite(report["max_displacement_m"]) and report["held_s"] > 0


@pytest.mark.integration
def test_baobab_holds_as_individual_attached_parts(baobab):
    model = import_ldraw(baobab.path, library=baobab.library, shadows=[baobab.shadow]).model
    _, report = hold(model)
    assert report["holds"], report["moved_bodies"][:3]
