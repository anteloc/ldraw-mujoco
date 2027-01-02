"""The debugger's web viewer: MuJoCo Studio showing and replaying the session."""

import socket
import time
import urllib.request

import mujoco
import numpy as np
import pytest

pytest.importorskip("mujoco.studio", reason="needs the debugger extra")

from ldraw_mujoco.session import Session  # noqa: E402
from ldraw_mujoco.viewer import Playback, framed, highlights, launch, summary  # noqa: E402

IDENTITY = "1 0 0 0 1 0 0 0 1"
# As in test_check.py: without shadows nothing attaches, so the upper plate falls.
OVERHANG = f"1 4 0 0 0 {IDENTITY} long.dat\n1 1 40 -8 0 {IDENTITY} long.dat\n"


def test_playback_plays_at_speed_and_stops_at_the_end():
    playback = Playback(playing=True, speed=2.0)
    playback.advance(0.5, end=3.0)
    assert playback.time == pytest.approx(1.0) and playback.playing
    playback.advance(5.0, end=3.0)
    assert (playback.time, playback.playing) == (3.0, False)
    playback.play(end=3.0)  # From the end, play starts over.
    assert (playback.time, playback.playing) == (0.0, True)


def test_playback_waits_for_a_growing_recording():
    playback = Playback(playing=True)
    playback.advance(2.0, end=0.5, complete=False)  # Only 0.5 s recorded so far.
    assert (playback.time, playback.playing) == (0.5, True)
    playback.advance(2.0, end=3.0, complete=True)
    assert (playback.time, playback.playing) == (2.5, True)


def test_seeking_pauses_the_playback():
    playback = Playback(playing=True)
    playback.seek(1.5, end=3.0)
    assert (playback.time, playback.playing) == (1.5, False)
    playback.advance(1.0, end=3.0)
    assert playback.time == 1.5
    playback.seek(9.0, end=3.0)
    assert playback.time == 3.0


def test_framing_aims_the_default_camera_at_the_parts(build):
    model = build(f"1 4 0 0 0 {IDENTITY} cube.dat\n1 4 400 0 0 {IDENTITY} cube.dat\n").model
    view = framed(model)
    assert view is not model and model.stat.extent != view.stat.extent
    # Two cubes 400 LDU (16 cm) apart, centered between them; not the 1 m ground.
    assert view.stat.center[0] == pytest.approx(0.08, abs=0.001)
    assert 0.16 < view.stat.extent < 0.5


def test_highlights_box_the_collision_hulls_of_moved_bodies(build):
    model = build(f"1 4 0 0 0 {IDENTITY} cube.dat\n1 4 400 0 0 {IDENTITY} cube.dat\n").model
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    moved = model.body(2).id
    (box,) = highlights(model, data, [moved])  # One hull: the visual mesh is not boxed.
    (hull,) = np.flatnonzero((model.geom_bodyid == moved) & (model.geom_group == 3))
    rotation = data.geom_xmat[hull].reshape(3, 3)
    center = data.geom_xpos[hull] + rotation @ model.geom_aabb[hull, :3]
    np.testing.assert_allclose(box.pos, center, atol=1e-6)
    assert np.all(box.size >= model.geom_aabb[hull, 3:]) and box.rgba[3] < 1
    assert highlights(model, data, []) == []


@pytest.fixture(scope="module")
def viewer(tmp_path_factory):
    """One viewer per test run: Studio keeps C++ state for the whole process."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    session = Session()
    with launch(session, port=port) as replay:
        yield session, replay, port
    session.close()


def eventually(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def test_the_page_is_served_cross_origin_isolated(viewer):
    _, _, port = viewer
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as page:
        assert page.status == 200
        assert page.headers["Cross-Origin-Opener-Policy"] == "same-origin"


def test_the_viewer_follows_the_session(viewer, tmp_path, attached):
    session, replay, _ = viewer
    path = tmp_path / "input.ldr"
    path.write_text(OVERHANG)
    session.import_ldraw(path, library=attached.library, shadows=[], cache=tmp_path / "cache")
    model = session.view.imported.model
    eventually(lambda: replay.handle.model.nbody == model.nbody)

    session.hold(seconds=1.0, settle=0.0)
    session.wait()
    run = session.view.run
    eventually(lambda: replay.playback.time > 0.1)  # A new run plays from the start.
    _, qpos = run.recording.frame_at(replay.playback.time)
    assert np.allclose(replay.handle.data.qpos, qpos) or replay.playback.playing

    session.reset()
    eventually(lambda: replay.handle.model.nbody == 1)  # The empty scene: world only.


def test_the_summary_names_the_verdict_and_the_moved_lines(viewer, tmp_path, attached):
    session, replay, _ = viewer
    assert summary(Session().view, Playback()).status == "No model: import one through the API"
    path = tmp_path / "input.ldr"
    path.write_text(OVERHANG)
    session.check(path, library=attached.library, shadows=[], cache=tmp_path / "cache", seconds=0.5)
    shown = summary(session.view, Playback())
    assert shown.status.startswith("input.ldr: crumbles at 0.")
    assert any("line 2" in part for part in shown.moved)
    assert shown.end == pytest.approx(0.5)
    moved = session.view.run.report["moved_bodies"]
    assert shown.moved_bodies == tuple(body["name"] for body in moved)


def test_no_physics_runs_in_the_viewer(viewer, monkeypatch):
    viewer[0].wait()  # The session's own recording steps, not the viewer.
    calls = []
    monkeypatch.setattr(mujoco, "mj_step", lambda *args, **kwargs: calls.append(args))
    time.sleep(0.2)  # The sim loop keeps syncing meanwhile.
    assert calls == []


def test_a_taken_port_fails_at_launch(viewer):
    _, _, port = viewer  # The running viewer holds it.
    with pytest.raises(RuntimeError, match=str(port)):
        with launch(Session(), port=port):
            pass
