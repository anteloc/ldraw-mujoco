"""The debugger session: one model in memory and its recorded hold run."""

import threading

import pytest

import ldraw_mujoco.session as session_module
from ldraw_mujoco.session import Conflict, Session
from ldraw_mujoco.simulation import hold

IDENTITY = "1 0 0 0 1 0 0 0 1"
# As in test_check.py: without shadows nothing attaches, so the upper plate falls.
OVERHANG = f"1 4 0 0 0 {IDENTITY} long.dat\n1 1 40 -8 0 {IDENTITY} long.dat\n"
STRICT = {"seconds": 1.0, "settle": 0.0}


@pytest.fixture
def source(tmp_path, attached):
    path = tmp_path / "input.ldr"
    path.write_text(OVERHANG)
    return path


@pytest.fixture
def options(tmp_path, attached):
    return {"library": attached.library, "shadows": [], "cache": tmp_path / "cache"}


@pytest.fixture
def session():
    session = Session()
    yield session
    session.close()


def without_wall_time(report):
    return {key: value for key, value in report.items() if key != "wall_s"}


def test_a_new_session_is_empty(session):
    assert session.view.imported is None and session.view.run is None
    assert session.status()["source"] is None


def test_import_replaces_the_model(session, source, options):
    report = session.import_ldraw(source, **options)
    first = session.view.imported
    assert first.report is report and session.status()["source"] == str(source.resolve())
    session.import_ldraw(source, **options)
    assert session.view.imported is not first


def test_hold_returns_holds_report_and_records_the_whole_fall(session, source, options):
    session.import_ldraw(source, **options)
    report = session.hold(**STRICT)
    _, expected = hold(session.view.imported.model, **STRICT)
    assert without_wall_time(report) == without_wall_time(expected)
    assert not report["holds"]
    run = session.view.run
    assert run.verdict_s == pytest.approx(report["held_s"]) and run.verdict_s < 0.5
    assert 2 in {part["line"] for part in run.moved}  # The falling plate, by source line.
    session.wait()
    times = run.recording.times
    assert times[0] == 0 and times[-1] == pytest.approx(1.0)  # Past the verdict.
    assert run.recording.complete


def test_a_repeated_hold_replays_the_stored_run(session, source, options, monkeypatch):
    session.import_ldraw(source, **options)
    first = session.hold(**STRICT)
    run = session.view.run
    monkeypatch.setattr(session_module, "hold", lambda *a, **k: pytest.fail("simulated again"))
    assert session.hold(**STRICT) == first and session.view.run is run
    monkeypatch.undo()
    session.hold(seconds=0.5, settle=0.0)
    assert session.view.run is not run


def test_a_new_import_stops_the_recording_and_clears_the_run(session, source, options):
    session.import_ldraw(source, **options)
    session.hold(seconds=600, settle=0.0)  # Minutes of recording after the verdict.
    recording = session.view.run.recording
    session.import_ldraw(source, **options)
    assert session.view.run is None
    frames = len(recording.times)
    assert recording.times[-1] < 600
    session.wait()
    assert len(recording.times) == frames and recording.complete  # Stopped for good.


def test_one_operation_at_a_time(session, source, options, monkeypatch):
    started, release = threading.Event(), threading.Event()
    real_import = session_module.import_ldraw

    def slow_import(*args, **kwargs):
        started.set()
        release.wait(10)
        return real_import(*args, **kwargs)

    monkeypatch.setattr(session_module, "import_ldraw", slow_import)
    worker = threading.Thread(target=session.import_ldraw, args=(source,), kwargs=options)
    worker.start()
    started.wait(10)
    assert session.view.activity == "importing"
    with pytest.raises(Conflict, match="busy"):
        session.hold()
    release.set()
    worker.join()
    assert session.view.activity == ""


def test_hold_needs_a_model(session):
    with pytest.raises(Conflict, match="import"):
        session.hold()


def test_check_shows_its_model_and_records_its_hold_stage(session, source, options):
    report = session.check(source, seconds=0.5, **options)
    assert report["failed_stage"] == "hold"
    run = session.view.run
    assert run.report is report["stages"]["hold"]
    assert run.verdict_s == pytest.approx(run.report["held_s"])
    assert 2 in {part["line"] for part in run.moved}
    session.wait()
    assert run.recording.times[-1] == pytest.approx(0.5)


def test_support_shows_its_model(session, source, options):
    report = session.support(source, **options)
    assert len(report["clusters"]) == 2
    assert session.view.imported is not None and session.view.run is None


def test_reset_empties_the_scene(session, source, options):
    session.import_ldraw(source, **options)
    session.hold(**STRICT)
    session.reset()
    assert session.view.imported is None and session.view.run is None
    assert session.status() == Session().status()
