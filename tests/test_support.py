"""Support: which clusters float, rest loose or sit off their studs, and how to fix them."""

import importlib

import pytest

from ldraw_mujoco import support

IDENTITY = "1 0 0 0 1 0 0 0 1"


@pytest.fixture
def run(tmp_path, attached):
    def supported(text, suffix=".ldr", **kwargs):
        path = tmp_path / ("input" + suffix)
        path.write_text(text)
        options = {"library": attached.library, "shadows": [attached.shadow]} | kwargs
        return support(path, cache=tmp_path / "cache", **options)

    return supported


def other(report):
    """The one cluster besides the main one."""
    (cluster,) = [c for c in report["clusters"] if c["status"] != "main"]
    return cluster


def test_each_parts_connectors_are_placed_once(run, monkeypatch):
    # The import places every part's connectors to match them; support reuses them
    # instead of loading the library and placing them all again.
    connections = importlib.import_module("ldraw_mujoco.connections")
    stage = importlib.import_module("ldraw_mujoco.support")
    original, calls = connections._placed, []

    def counted(index, *args):
        calls.append(index)
        return original(index, *args)

    monkeypatch.setattr(connections, "_placed", counted)
    monkeypatch.setattr(stage, "_placed", counted, raising=False)
    report = run(f"1 4 0 0 0 {IDENTITY} long.dat\n1 1 10 -8 0 {IDENTITY} long.dat\n")
    assert sorted(calls) == [0, 1]
    assert report["statuses"] == {"main": 1, "misaligned": 1}


def test_attached_stack_is_one_main_cluster(run):
    report = run(f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 0 -8 0 {IDENTITY} plate.dat\n")
    (cluster,) = report["clusters"]
    assert (cluster["status"], cluster["size"], cluster["grounded"]) == ("main", 2, True)


def test_plate_half_a_stud_off_gets_a_seating_move(run):
    report = run(f"1 4 0 0 0 {IDENTITY} long.dat\n1 1 10 -8 0 {IDENTITY} long.dat\n")
    cluster = other(report)
    assert cluster["status"] == "misaligned"
    assert cluster["move_ldu"] == [-10, 0, 0] and cluster["seats"] == 3
    assert cluster["edit"]["line"] == 2


def test_plate_hovering_just_above_gets_a_seating_move(run):
    cluster = other(run(f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 0 -16 0 {IDENTITY} plate.dat\n"))
    assert cluster["status"] == "misaligned"
    assert cluster["move_ldu"] == [0, 8, 0]
    assert cluster["drop_ldu"] == pytest.approx(8, abs=0.5)


def test_plate_far_above_floats_with_its_drop_distance(run):
    cluster = other(run(f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 0 -48 0 {IDENTITY} plate.dat\n"))
    assert cluster["status"] == "floating"
    assert cluster["drop_ldu"] == pytest.approx(40, abs=0.5)
    assert cluster["onto"]["line"] == 1
    assert cluster["move_ldu"] == [0, 40, 0]  # Straight down onto the plate.


def test_part_without_connectors_resting_on_another_is_loose(run):
    # cube.dat has no connector metadata; it lies flush on the plate.
    cluster = other(run(f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 0 -8 0 {IDENTITY} cube.dat\n"))
    assert cluster["status"] == "loose"


@pytest.fixture(scope="module")
def west_front(cathedral):
    return support(
        cathedral.path,
        library=cathedral.library,
        shadows=[cathedral.shadow],
        sections=["cathedral-west-front.ldr"],
    )


def in_section(report, section):
    return [c for c in report["clusters"] if c["edit"]["section"] == section]


@pytest.mark.integration
def test_cathedral_cross_floats_above_the_west_front(west_front):
    (cross,) = [c for c in west_front["clusters"] if c["root"]["section"] == "cathedral-cross.ldr"]
    assert cross["status"] == "floating"
    assert cross["drop_ldu"] > 1 and cross["onto"]["section"] == "cathedral-west-front.ldr"
    # The whole cross instance is one cluster: move its placement line.
    assert cross["edit"]["section"] == "cathedral-west-front.ldr"


@pytest.mark.integration
def test_cathedral_rose_window_plates_sit_off_their_studs(west_front):
    # 16 round plates: half lie off a stud they could seat on, half on nothing at all.
    roses = [
        c for c in west_front["clusters"] if c["root"]["section"] == "cathedral-rose-eight.ldr"
    ]
    statuses = [c["status"] for c in roses]
    assert len(roses) == 16 and set(statuses) == {"misaligned", "loose"}
    assert statuses.count("misaligned") == 8


def test_moves_are_given_in_the_edit_lines_own_coordinates(run):
    # The upper plate sits in a submodel turned 180 degrees: the world move -10 in X
    # is +10 in X on its line.
    turned = "-1 0 0 0 1 0 0 0 -1"
    text = (
        f"0 FILE main.ldr\n1 4 0 0 0 {IDENTITY} long.dat\n1 16 10 -8 0 {turned} upper.ldr\n"
        f"0 FILE upper.ldr\n1 1 0 0 0 {IDENTITY} long.dat\n1 1 0 0 40 {IDENTITY} plate.dat\n"
    )
    clusters = [c for c in run(text, suffix=".mpd")["clusters"] if c["status"] == "misaligned"]
    long_plate = next(c for c in clusters if c["root"]["reference"] == "long.dat")
    assert long_plate["move_world_ldu"] == [-10, 0, 0]
    assert long_plate["edit"]["section"] == "upper.ldr" and long_plate["move_ldu"] == [10, 0, 0]


@pytest.mark.integration
def test_cathedral_flying_buttress_half_a_stud_off_the_plaza(cathedral):
    report = support(
        cathedral.path,
        library=cathedral.library,
        shadows=[cathedral.shadow],
        sections=["cathedral-flying-buttress.ldr:17", "cathedral-foundation.ldr"],
    )
    buttress = [
        c for c in report["clusters"] if c["root"]["section"] == "cathedral-flying-buttress.ldr"
    ]
    moves = [c["move_ldu"] for c in buttress if c["status"] == "misaligned"]
    assert [0, 0, 10] in moves or [0, 0, -10] in moves
