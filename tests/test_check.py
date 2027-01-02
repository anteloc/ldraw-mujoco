"""The staged check: interference and support first, then hold, with fix hints."""

import json

import pytest

from ldraw_mujoco import check, import_ldraw
from ldraw_mujoco.cli import main

IDENTITY = "1 0 0 0 1 0 0 0 1"
# One stud holds the upper 1 x 3 plate; its center of mass is beyond the lower plate.
OVERHANG = f"1 4 0 0 0 {IDENTITY} long.dat\n1 1 40 -8 0 {IDENTITY} long.dat\n"


@pytest.fixture
def run(tmp_path, attached):
    def checked(text, **kwargs):
        path = tmp_path / "input.ldr"
        path.write_text(text)
        options = {"library": attached.library, "shadows": [attached.shadow]} | kwargs
        return check(path, cache=tmp_path / "cache", **options)

    return checked


def test_missing_shadow_library_fails_before_any_stage(tmp_path, attached, monkeypatch):
    import ldraw_mujoco.checks as checks

    path = tmp_path / "input.ldr"
    path.write_text(OVERHANG)
    monkeypatch.delenv("LDCAD_SHADOW_LIB", raising=False)
    monkeypatch.setattr(checks, "interference", lambda *a, **k: pytest.fail("ran a stage"))
    with pytest.raises(ValueError, match="LDCAD_SHADOW_LIB"):
        check(path, library=attached.library, cache=tmp_path / "cache")


def test_interference_stops_the_check_before_physics(run):
    report = run(f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 10 0 0 {IDENTITY} plate.dat\n")
    assert (report["passed"], report["failed_stage"]) == (False, "interference")
    assert list(report["stages"]) == ["interference", "support"]
    # Plates 8 LDU thick, side by side and 10 LDU into each other: 4 LDU deep.
    assert report["stages"]["interference"]["pairs"][0]["depth_ldu"] == pytest.approx(4, abs=0.5)


def test_attached_overhang_holds_as_one_cluster(run):
    report = run(OVERHANG, seconds=0.5)
    assert (report["passed"], report["failed_stage"]) == (True, None)
    assert list(report["stages"]) == ["interference", "support", "hold"]
    (cluster,) = report["stages"]["support"]["clusters"]
    assert cluster["lines"] == [1, 2]


def test_unattached_overhang_names_the_falling_line(run):
    report = run(OVERHANG, shadows=[], seconds=0.5)
    assert (report["passed"], report["failed_stage"]) == (False, "hold")
    assert len(report["stages"]["support"]["clusters"]) == 2
    moved = report["stages"]["hold"]["moved_parts"]
    assert 2 in {part["line"] for part in moved}


def test_check_reuses_an_import_and_records_its_hold(tmp_path, attached):
    path = tmp_path / "input.ldr"
    path.write_text(OVERHANG)
    libraries = {"library": attached.library, "shadows": [], "cache": tmp_path / "cache"}
    times = []

    def without_wall_time(report):
        report["stages"]["hold"].pop("wall_s")
        return report

    plain = check(path, seconds=0.5, **libraries)
    imported = import_ldraw(path, **libraries)
    reused = check(
        path, seconds=0.5, imported=imported, record=lambda data: times.append(data.time), **libraries
    )
    assert without_wall_time(reused) == without_wall_time(plain)
    assert times[0] == 0 and times[-1] == pytest.approx(reused["stages"]["hold"]["held_s"])


def test_all_stages_continue_past_a_failure(run):
    text = f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 10 0 0 {IDENTITY} plate.dat\n"
    report = run(text, all_stages=True, seconds=0.2)
    assert report["failed_stage"] == "interference"
    assert list(report["stages"]) == ["interference", "support", "hold"]


def test_cli_writes_the_report_and_the_scene(tmp_path, attached, capsys):
    path, output = tmp_path / "input.ldr", tmp_path / "check"
    path.write_text(OVERHANG)
    argv = [
        "check",
        str(path),
        "--library",
        str(attached.library),
        "--shadow",
        str(attached.shadow),
    ]
    assert main([*argv, "--seconds", "0.5", "--output-dir", str(output)]) == 0
    report = json.loads((output / "check.json").read_text())
    assert report["passed"] and (output / "scene.xml").exists()
    assert "passed" in capsys.readouterr().out


@pytest.mark.integration
def test_baobab_fails_on_interference_and_otherwise_holds(baobab):
    options = {"library": baobab.library, "shadows": [baobab.shadow]}
    report = check(baobab.path, **options)
    assert report["failed_stage"] == "interference"
    assert len(report["stages"]["interference"]["pairs"]) == 24
    report = check(baobab.path, all_stages=True, **options)
    assert len(report["stages"]["support"]["clusters"]) == 1
    assert report["stages"]["hold"]["holds"]


@pytest.mark.integration
def test_fixed_baobab_passes_every_stage(baobab):
    report = check(baobab.fixed, library=baobab.library, shadows=[baobab.shadow])
    assert (report["passed"], report["failed_stage"]) == (True, None)
    assert len(report["stages"]["support"]["clusters"]) == 1


@pytest.mark.integration
def test_fixed_gear_drive_shafts_turn_in_their_bearings_and_hold(gear_drive):
    options = {"library": gear_drive.library, "shadows": [gear_drive.shadow]}
    original = check(gear_drive.path, all_stages=True, **options)
    assert original["failed_stage"] == "interference"
    # The shafts hinge in both rails' bearings and tie them together; the base stays loose.
    clusters = original["stages"]["support"]["clusters"]
    assert [cluster["size"] for cluster in clusters] == [22, 1]
    assert clusters[1]["root"]["comment"].startswith("base")
    report = check(gear_drive.fixed, **options)
    assert report["passed"]
    (cluster,) = report["stages"]["support"]["clusters"]
    assert cluster["size"] == 23
