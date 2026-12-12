"""Parts attach where their connectors mate: rigidly, by friction-held hinges, or in loops."""

import importlib

import mujoco
import numpy as np
import pytest

from ldraw_mujoco import import_ldraw
from ldraw_mujoco.connections import Link, forest
from ldraw_mujoco.simulation import hold

IDENTITY = "1 0 0 0 1 0 0 0 1"
# 30 degrees about Y with three decimals, like the rounded matrices of real models.
ROUNDED = "0.866 0 0.5 0 1 0 -0.5 0 0.866"
# 90 degrees about X: a vertical pin then lies along LDraw Z.
LYING = "1 0 0 0 0 -1 0 1 0"


def test_studs_attach_rigidly(attached, build):
    stack = f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 0 -8 0 {IDENTITY} plate.dat\n"
    result = attached(stack)
    lower, upper = result.report["bodies"]
    assert (lower["joint"], upper["parent"], upper["joint"]) == ("free", lower["name"], "rigid")
    assert (result.model.njnt, result.model.nq) == (1, 7)
    assert result.report["links"][0]["parts"] == [["0", "1"]]
    assert result.report["connections"]["unlinked_parts"] == []
    free = build(stack)  # Without their shadow metas the plates have no connectors.
    assert (free.model.njnt, free.model.nq) == (2, 14)
    assert free.report["links"] == [] and free.report["connections"]["unlinked_parts"] == ["0", "1"]


@pytest.mark.parametrize("matrix,part", [(ROUNDED, "plate.dat"), (IDENTITY, "square.dat")])
def test_rounded_rotations_and_square_sockets_attach(attached, matrix, part):
    result = attached(f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 0 -8 0 {matrix} {part}\n")
    assert result.report["bodies"][1]["joint"] == "rigid"


@pytest.mark.parametrize("matrix,axis", [(IDENTITY, [0, 0, 1]), (LYING, [0, 1, 0])])
def test_pin_turns_in_its_hole_against_friction(attached, matrix, axis):
    text = f"1 4 0 0 0 {matrix} beam.dat\n1 1 -20 0 0 {matrix} pin.dat\n"
    model = attached(text).model
    assert model.jnt_type[1] == mujoco.mjtJoint.mjJNT_HINGE
    np.testing.assert_allclose(np.abs(model.jnt_axis[1]), axis, atol=1e-9)
    dof = model.jnt_dofadr[1]
    assert model.dof_frictionloss[dof] == pytest.approx(0.01)
    assert model.dof_solimp[dof, 0] == pytest.approx(0.9999)  # Hard friction: no creep.


@pytest.mark.parametrize("part,joint", [("onepin.dat", "hinge"), ("twopins.dat", "rigid")])
def test_pins_on_two_axes_lock_two_parts_together(attached, part, joint):
    # One built-in pin lets the beam above turn; two on parallel axes lock it.
    text = f"1 4 0 0 0 {IDENTITY} {part}\n1 1 0 -8 0 {IDENTITY} beam.dat\n"
    lower, upper = attached(text).report["bodies"]
    assert (upper["parent"], upper["joint"]) == (lower["name"], joint)


def test_two_pins_through_two_beams_close_a_loop(attached):
    text = (
        f"1 4 0 0 0 {IDENTITY} beam.dat\n1 1 0 -8 0 {IDENTITY} beam.dat\n"
        f"1 1 -20 0 0 {IDENTITY} pin.dat\n1 1 20 0 0 {IDENTITY} pin.dat\n"
    )
    result = attached(text)
    joints = sorted(b["joint"] for b in result.report["bodies"])
    assert joints == ["free", "hinge", "hinge", "hinge"]
    (loop,) = [link for link in result.report["links"] if link["constraint"] == "loop"]
    assert loop["kind"] == "hinge"
    for model in (result.model, mujoco.MjModel.from_xml_string(result.spec.to_xml())):
        assert (model.njnt, model.neq, model.nexclude) == (4, 1, 1)
        assert model.eq_type[0] == mujoco.mjtEq.mjEQ_CONNECT
        data = mujoco.MjData(model)
        mujoco.mj_forward(model, data)
        # The loop constraint holds in the imported pose.
        equality = data.efc_type == mujoco.mjtConstraint.mjCNSTR_EQUALITY
        np.testing.assert_allclose(data.efc_pos[equality], 0, atol=1e-9)


def test_overlapping_hulls_of_connected_parts_do_not_push(attached):
    # Two discs turn on the two pins of one beam and overlap like meshing gears: a
    # convex hull fills gear teeth. Held together by connectors, their hulls do not
    # collide. A loose cube on one disc is its own cluster and keeps its contact.
    text = (
        f"1 4 0 0 0 {IDENTITY} beam.dat\n"
        f"1 1 -20 0 0 {IDENTITY} pin.dat\n1 1 20 0 0 {IDENTITY} pin.dat\n"
        f"1 1 -20 -8 0 {IDENTITY} disc.dat\n1 4 20 -8 0 {IDENTITY} disc.dat\n"
        f"1 4 -30 -14 0 {IDENTITY} cube.dat\n"
    )
    result = attached(text)
    (excluded,) = result.report["excluded_hull_overlaps"]
    assert excluded["parts"] == ["3", "4"] and excluded["depth_m"] > 0.003
    assert result.model.nexclude == 1
    data = mujoco.MjData(result.model)
    mujoco.mj_forward(result.model, data)
    cube = result.model.body(result.report["bodies"][5]["name"]).id
    touching = [c.dist for c in data.contact if cube in result.model.geom_bodyid[c.geom]]
    assert min(touching) < -0.0002  # The loose cube still collides where it overlaps.


def test_overhang_holds_only_when_attached(attached, build):
    # One stud holds the upper plate, whose center of mass is beyond the lower
    # plate's edge. Without the shadow metas (build), nothing attaches it.
    text = f"1 4 0 0 0 {IDENTITY} long.dat\n1 1 40 -8 0 {IDENTITY} long.dat\n"
    for imported, holds in ((attached, True), (build, False)):
        model = imported(text).model
        _, report = hold(model, seconds=0.5, settle=0)
        assert report["holds"] is holds and report["numerically_valid"]


def test_only_studs_that_can_reach_a_part_are_tested_against_it(attached, monkeypatch):
    # pyldraw3 tests every stud of a part against every candidate partner; a stud
    # outside the partner's box can never pass its first test, so it is not tried.
    inspection = importlib.import_module("ldraw.inspection")
    original, calls = inspection._entry_face_residual, []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(inspection, "_entry_face_residual", counted)
    # connections.py calls pyldraw3's helper through its own import.
    connections = importlib.import_module("ldraw_mujoco.connections")
    monkeypatch.setattr(connections, "_entry_face_residual", counted, raising=False)
    corner = f"1 4 0 0 0 {IDENTITY} base.dat\n1 1 90 -8 90 {IDENTITY} plate.dat\n"
    result = attached(corner)
    assert result.report["bodies"][1]["joint"] == "rigid"  # Seated on the corner stud.
    assert 0 < len(calls) < 10  # The stud under the plate, not all 100 of the base.


def test_each_stud_is_compared_only_with_sockets_on_its_axis(attached, monkeypatch):
    # pyldraw3 compares a stud with every socket of the other part; only sockets
    # within the tolerance of the stud's axis line can match, so only those are tried.
    inspection = importlib.import_module("ldraw.inspection")
    original, calls = inspection._strict_stud_candidate, []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(inspection, "_strict_stud_candidate", counted)
    stacked = f"1 4 0 0 0 {IDENTITY} base.dat\n1 1 0 -8 0 {IDENTITY} base.dat\n"
    result = attached(stacked)
    assert result.report["bodies"][1]["joint"] == "rigid"
    assert result.report["links"][0]["contact_count"] == 100
    assert len(calls) < 1000  # Not 100 studs x 100 sockets.


@pytest.mark.integration
@pytest.mark.parametrize("fixture", ["baobab", "gear_drive"])
def test_contacts_match_pyldraw3s_own_matcher(request, fixture):
    from ldraw import ModelInspection

    from ldraw_mujoco.connections import TOLERANCE, mated_contacts, place
    from ldraw_mujoco.geometry import Document
    from ldraw_mujoco.library import load_library

    model = request.getfixturevalue(fixture)
    parts, _, _ = load_library(model.library, [model.shadow])
    document = Document(model.path, parts)
    occurrences = document.occurrences()
    placed = place(parts, occurrences, skip=document.models.keys())
    reference = ModelInspection(
        bounds=None,
        occurrences=placed,
        skipped_geometry=(),
        diagnostics=(),
        occurrence_count=len(occurrences),
    ).connection_contacts(tolerance=TOLERANCE)
    assert mated_contacts(placed, len(occurrences)) == reference


def link(kind):
    return Link(kind, np.zeros(3), np.array([0.0, -1.0, 0.0]), ())


def kinds(tree):
    return [(body, parent, link and link.kind) for body, parent, link in tree]


def test_forest_takes_rigid_links_first():
    # The hinge between 0 and 1 is locked: both are rigidly joined through 2.
    tree, loops = forest(3, {(0, 1): link("hinge"), (0, 2): link("rigid"), (1, 2): link("rigid")})
    assert kinds(tree) == [(0, None, None), (2, 0, "rigid"), (1, 2, "rigid")]
    assert loops == []


def test_forest_closes_joint_loops_and_roots_trees_at_their_first_body():
    hinges = {(0, 1): link("hinge"), (0, 2): link("hinge"), (1, 2): link("hinge")}
    tree, loops = forest(5, {**hinges, (3, 4): link("ball")})
    assert kinds(tree) == [
        (0, None, None),
        (1, 0, "hinge"),
        (2, 0, "hinge"),
        (3, None, None),
        (4, 3, "ball"),
    ]
    assert [(a, b) for a, b, _ in loops] == [(1, 2)]


@pytest.mark.integration
def test_sample_parts_attach_by_their_connections(sample):
    result = import_ldraw(
        sample.report["source"],
        library=sample.report["library"],
        shadows=sample.report["shadows"],
    )
    bodies = {b["instance_id"]: b for b in result.report["bodies"]}

    def joined(child, parent, joint):
        return (bodies[child]["parent"], bodies[child]["joint"]) == (bodies[parent]["name"], joint)

    # Tyres press onto rims, and rims turn on the wheel holders' pins.
    holders = {"0/19": "0/18", "0/46": "0/45", "0/47": "0/44", "0/48": "0/44", "0/49": "0/45"}
    for wheel, holder in holders.items():
        assert joined(f"{wheel}/1", f"{wheel}/0", "rigid")
        assert joined(f"{wheel}/0", holder, "hinge")
    # Minifigure legs swing on the hips.
    assert joined("1/8", "1/3", "hinge") and joined("1/9", "1/3", "hinge")
    _, report = hold(result.model, seconds=1)
    assert report["numerically_valid"]


def rows(matrix):
    return " ".join(f"{value:.6f}" for value in np.asarray(matrix).ravel())


# 45 degrees about Y, like the baobab's bricks and arches on single studs.
YAW45 = rows([[0.707107, 0, 0.707107], [0, 1, 0], [-0.707107, 0, 0.707107]])


@pytest.mark.parametrize("matrix", [IDENTITY, YAW45])
def test_deep_square_socket_sits_on_a_stud_at_any_yaw(attached, matrix):
    stack = f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 0 -24 0 {matrix} deep.dat\n"
    assert attached(stack).report["bodies"][1]["joint"] == "rigid"


def test_deep_socket_rolled_on_a_side_stud_attaches(attached):
    # side.dat's stud points along -Z from (0, 10, -10). The brick's local -Y
    # (its top) points the same way, rolled 16 degrees about the stud axis, and
    # its socket opening 24 LDU below its origin meets the stud base.
    angle = np.radians(16)
    roll = [[np.cos(angle), -np.sin(angle), 0], [np.sin(angle), np.cos(angle), 0], [0, 0, 1]]
    sideways = np.array(roll) @ [[1, 0, 0], [0, 0, -1], [0, 1, 0]]
    text = f"1 4 0 0 0 {IDENTITY} side.dat\n1 1 0 10 -34 {rows(sideways)} deep.dat\n"
    result = attached(text)
    assert result.report["bodies"][1]["joint"] == "rigid"
    assert result.report["connections"]["unlinked_parts"] == []


def test_cone_tip_with_an_axle_hole_sits_on_a_stud(attached):
    stack = f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 0 -24 0 {IDENTITY} cone.dat\n"
    assert attached(stack).report["bodies"][1]["joint"] == "rigid"


@pytest.mark.parametrize("position", ["2 -24 0", "0 -22 0"])
def test_deep_socket_two_ldu_off_its_stud_stays_free(attached, position):
    text = f"1 4 0 0 0 {IDENTITY} plate.dat\n1 1 {position} {IDENTITY} deep.dat\n"
    assert attached(text).report["bodies"][1]["joint"] == "free"


@pytest.mark.parametrize("brick,joint", [("technic.dat", "hinge"), ("keyed.dat", "rigid")])
def test_axle_turns_in_a_round_hole_and_locks_in_an_axle_hole(attached, brick, joint):
    # LYING turns the axle's local Y onto Z, through the hole 10 LDU below the brick top.
    text = f"1 4 0 0 0 {IDENTITY} {brick}\n1 1 0 10 0 {LYING} axle.dat\n"
    result = attached(text)
    assert result.report["bodies"][1]["joint"] == joint
    if joint == "hinge":
        model = result.model
        np.testing.assert_allclose(np.abs(model.jnt_axis[1]), [0, 1, 0], atol=1e-9)  # LDraw Z


def test_axle_beside_a_round_hole_stays_free(attached):
    text = f"1 4 0 0 0 {IDENTITY} technic.dat\n1 1 0 12 0 {LYING} axle.dat\n"
    assert attached(text).report["bodies"][1]["joint"] == "free"


@pytest.mark.integration
def test_baobab_attaches_into_one_rigid_tree(baobab):
    result = import_ldraw(baobab.path, library=baobab.library, shadows=[baobab.shadow])
    joints = [body["joint"] for body in result.report["bodies"]]
    assert joints.count("free") == 1 and set(joints) == {"free", "rigid"}
    assert result.report["connections"]["unlinked_parts"] == []
