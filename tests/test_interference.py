"""Interference: placed parts whose exact surfaces lie inside one another."""

import json

import pytest

from ldraw_mujoco import interference
from ldraw_mujoco.cli import main

IDENTITY = "1 0 0 0 1 0 0 0 1"
MIRROR = "-1 0 0 0 1 0 0 0 1"


@pytest.fixture
def check(tmp_path, small_library):
    def run(text, **kwargs):
        path = tmp_path / "input.ldr"
        path.write_text(text)
        return interference(path, library=small_library, cache=tmp_path / "cache", **kwargs)

    return run


def cubes(second, matrix=IDENTITY):
    """Two 20 x 8 x 20 cubes, the second one placed at ``second``."""
    x, y, z = second
    return f"1 4 0 0 0 {IDENTITY} cube.dat\n1 1 {x} {y} {z} {matrix} cube.dat\n"


@pytest.mark.parametrize("second", [(0, -8, 0), (20, 0, 0), (19.7, 0, 0), (0, 0, 20.5)])
def test_touching_or_rounding_overlaps_are_not_interference(check, second):
    report = check(cubes(second))
    assert report["pairs"] == []
    assert report["occurrence_count"] == 2


@pytest.mark.parametrize("matrix", [IDENTITY, MIRROR])
def test_overlapping_parts_report_their_depth_and_lines(check, matrix):
    report = check(cubes((17, 0, 0), matrix))
    (pair,) = report["pairs"]
    assert pair["depth_ldu"] == pytest.approx(3, abs=0.5)
    assert [part["line"] for part in pair["parts"]] == [1, 2]
    assert [part["reference"] for part in pair["parts"]] == ["cube.dat", "cube.dat"]
    x, _, _ = pair["deepest_point_ldu"]
    assert 7 <= x <= 10  # Inside the 3 LDU wide overlap.


def test_part_hidden_inside_another_is_reported(check):
    # The 12 x 4 x 12 knob lies wholly inside the cube: no surfaces cross.
    report = check(f"1 4 0 0 0 {IDENTITY} cube.dat\n1 1 0 6 0 {IDENTITY} knob.dat\n")
    (pair,) = report["pairs"]
    assert pair["depth_ldu"] > 1


def test_stud_inside_a_solid_part_is_reported(check):
    # A cube has no cavity, so the brick's stud below is buried in it.
    (pair,) = check(f"1 4 0 0 0 {IDENTITY} brick.dat\n1 1 0 -8 0 {IDENTITY} cube.dat\n")["pairs"]
    assert pair["depth_ldu"] == pytest.approx(4, abs=0.5)  # The stud top is 4 LDU deep.


def test_tolerance_is_explicit(check):
    assert check(cubes((19.7, 0, 0)), tolerance=0.1)["pairs"]
    with pytest.raises(ValueError, match="tolerance"):
        check(cubes((17, 0, 0)), tolerance=-1)


def test_cli_exits_nonzero_and_writes_the_report(tmp_path, small_library, capsys):
    path, report = tmp_path / "input.ldr", tmp_path / "interference.json"
    for second, code in (((20, 0, 0), 0), ((17, 0, 0), 1)):
        path.write_text(cubes(second))
        argv = ["interference", str(path), "--library", str(small_library), "--report", str(report)]
        assert main(argv) == code
        assert len(json.loads(report.read_text())["pairs"]) == code
    assert "1 interpenetrating pair" in capsys.readouterr().out


def names(pair):
    return frozenset(part["comment"].split(":")[0] for part in pair["parts"])


# Measured with exact surfaces and confirmed in renders: every limb-pad spray
# reaches into the cap pad's leaf plate above it, neighbouring sprays on each
# leaf plate cross, and arch feet yawed 45 degrees on adjacent cone studs meet.
BAOBAB = {
    frozenset(pair)
    for pair in [
        *[("outer-spray-20", "leaf-scaffold-23"), ("outer-spray-36", "leaf-scaffold-39")],
        *[("outer-spray-54", "leaf-scaffold-57"), ("outer-spray-71", "leaf-scaffold-74")],
        *[(f"outer-spray-{a}", f"outer-spray-{a + 1}") for a in (18, 24, 34, 40, 52, 58, 69, 75)],
        *[(f"outer-spray-{a}", f"outer-spray-{a + 1}") for a in (19, 25, 35, 41, 53, 59, 70, 76)],
        *[("arched-limb-10", "arched-limb-27"), ("arched-limb-10", "arched-limb-61")],
        *[("arched-limb-27", "arched-limb-43"), ("arched-limb-43", "arched-limb-61")],
    ]
}


@pytest.mark.integration
def test_baobab_reports_exactly_its_interpenetrating_parts(baobab):
    report = interference(baobab.path, library=baobab.library)
    assert report["occurrence_count"] == 77
    assert {names(pair) for pair in report["pairs"]} == BAOBAB
    depths = [pair["depth_ldu"] for pair in report["pairs"]]
    assert depths == sorted(depths, reverse=True)
    assert min(depths) > 0.5


@pytest.mark.integration
def test_fixed_baobab_is_clear_below_rounding(baobab):
    # Seated studs and flush faces measure up to about 0.12 LDU on sampled surfaces.
    assert interference(baobab.fixed, library=baobab.library, tolerance=0.15)["pairs"] == []


@pytest.mark.integration
def test_gear_drive_rails_half_a_stud_off_the_base(gear_drive):
    pairs = interference(gear_drive.path, library=gear_drive.library)["pairs"]
    assert {names(pair) for pair in pairs} == {
        frozenset({"base", "rail_-24_-40"}),
        frozenset({"base", "rail_-24_40"}),
    }
    assert interference(gear_drive.fixed, library=gear_drive.library)["pairs"] == []
