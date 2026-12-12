from pathlib import Path
from types import SimpleNamespace

import pytest
import trimesh

from ldraw_mujoco import import_ldraw, library


def box_dat(description, extents, offset):
    box = trimesh.creation.box(extents=extents)
    box.apply_translation(offset)
    records = [description, "0 BFC CERTIFY CCW"]
    for face in box.faces:
        coords = " ".join(str(x) for x in box.vertices[face].flatten())
        records.append("3 16 " + coords)
    return "\n".join(records) + "\n"


@pytest.fixture(autouse=True, scope="session")
def _temporary_cache(tmp_path_factory):
    """Keep test runs out of the user's cache folder: one temporary cache per session."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(library, "CACHE", tmp_path_factory.mktemp("cache"))
        yield


@pytest.fixture
def small_library(tmp_path):
    root = tmp_path / "library"
    (root / "parts").mkdir(parents=True)
    (root / "p").mkdir()
    (root / "LDConfig.ldr").write_text(
        "0 !COLOUR Red CODE 4 VALUE #C91A09 EDGE #333333\n"
        "0 !COLOUR Blue CODE 1 VALUE #0055BF EDGE #333333\n"
        "0 !COLOUR Light_Grey CODE 7 VALUE #9BA19D EDGE #333333\n"
        "0 !COLOUR White CODE 15 VALUE #FFFFFF EDGE #333333\n"
        "0 !COLOUR Trans_Clear CODE 47 VALUE #FCFCFC EDGE #C3C3C3 ALPHA 128\n"
    )
    (root / "parts/cube.dat").write_text(box_dat("0 Synthetic test brick", [20, 8, 20], [0, 4, 0]))
    # A 4 LDU stud primitive on the cube top; hulls skip it, visuals keep it.
    (root / "p/stud.dat").write_text(box_dat("0 Stud", [12, 4, 12], [0, -2, 0]))
    identity = "0 0 0 1 0 0 0 1 0 0 0 1"
    (root / "parts/brick.dat").write_text(
        f"0 Synthetic studded brick\n1 16 {identity} cube.dat\n1 16 {identity} stud.dat\n"
    )
    (root / "parts/knob.dat").write_text(f"0 Synthetic stud-only part\n1 16 {identity} stud.dat\n")
    return root


@pytest.fixture
def build(tmp_path, small_library):
    def run(text, suffix=".ldr", **kwargs):
        path = tmp_path / ("input" + suffix)
        path.write_text(text)
        return import_ldraw(
            path, library=small_library, shadows=[], cache=tmp_path / "cache", **kwargs
        )

    return run


# Synthetic parts (box extents, offset) and LDCad snap metas written like
# data/offLibShadow: a stud and its socket both extend along local -Y.
CONNECTED_PARTS = {
    # A 1 x 1 plate: a stud on top, a round socket below.
    "plate.dat": (
        [20, 8, 20],
        [0, 4, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=one] [secs=R 6 4]\n"
        "0 !LDCAD SNAP_CYL [gender=F] [caps=one] [secs=R 6 4] [pos=0 8 0]\n",
    ),
    # Real 1 x 1 and 1 x N plates have square sockets.
    "square.dat": (
        [20, 8, 20],
        [0, 4, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=one] [secs=R 6 4]\n"
        "0 !LDCAD SNAP_CYL [gender=F] [caps=one] [secs=S 6 4] [pos=0 8 0]\n",
    ),
    # A 1 x 3 plate.
    "long.dat": (
        [60, 8, 20],
        [0, 4, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=one] [secs=R 6 4] [grid=C 3 1 20 0]\n"
        "0 !LDCAD SNAP_CYL [gender=F] [caps=one] [secs=R 6 4] [pos=0 8 0] [grid=C 3 1 20 0]\n",
    ),
    # A wide disc with a pin hole in its middle, like a gear on a pin.
    "disc.dat": (
        [50, 8, 50],
        [0, 4, 0],
        "0 !LDCAD SNAP_CYL [gender=F] [caps=none] [secs=R 4 8] [center=true] [pos=0 4 0]\n",
    ),
    # A 10 x 10 plate: 100 studs on top, 100 round sockets below.
    "base.dat": (
        [200, 8, 200],
        [0, 4, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=one] [secs=R 6 4] [grid=C 10 C 10 20 20]\n"
        "0 !LDCAD SNAP_CYL [gender=F] [caps=one] [secs=R 6 4] [pos=0 8 0] "
        "[grid=C 10 C 10 20 20]\n",
    ),
    # A beam with two vertical pin holes, and a pin long enough for two beams.
    "beam.dat": (
        [60, 8, 20],
        [0, 4, 0],
        "0 !LDCAD SNAP_CYL [gender=F] [caps=none] [secs=R 4 8] [center=true] [pos=0 4 0] "
        "[grid=C 2 1 40 0]\n",
    ),
    "pin.dat": (
        [6, 16, 6],
        [0, 0, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=none] [secs=R 4 16] [center=true]\n",
    ),
    # Beams with built-in pins rising 12 LDU into a beam above: one, or two on parallel axes.
    "onepin.dat": (
        [60, 8, 20],
        [0, 4, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=none] [secs=R 4 16] [center=true] [pos=-20 -4 0]\n",
    ),
    "twopins.dat": (
        [60, 8, 20],
        [0, 4, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=none] [secs=R 4 16] [center=true] [pos=0 -4 0] "
        "[grid=C 2 1 40 0]\n",
    ),
    # A 1 x 1 brick: its socket is the whole square cavity (87087, 88292), not 4 LDU deep.
    "deep.dat": (
        [20, 24, 20],
        [0, 12, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=one] [secs=R 6 4]\n"
        "0 !LDCAD SNAP_CYL [gender=F] [caps=one] [secs=S 6 20] [pos=0 24 0]\n",
    ),
    # A Technic axle along local Y, like 3707: LDCad axles are A 6, round holes R 6.
    "axle.dat": (
        [12, 80, 12],
        [0, 0, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=none] [secs=A 6 80] [center=true] [slide=true]\n",
    ),
    # A 1 x 2 Technic brick, like 3700: a round hole along Z, centre 10 LDU below the top.
    "technic.dat": (
        [40, 24, 20],
        [0, 12, 0],
        "0 !LDCAD SNAP_CYL [gender=F] [caps=none] [secs=R 6 20] [center=true] [slide=true] "
        "[pos=0 10 0] [ori=1 0 0 0 0 1 0 -1 0]\n",
    ),
    # The same brick with a keyed (axle) hole instead.
    "keyed.dat": (
        [40, 24, 20],
        [0, 12, 0],
        "0 !LDCAD SNAP_CYL [gender=F] [caps=none] [secs=A 6 20] [center=true] [slide=true] "
        "[pos=0 10 0] [ori=1 0 0 0 0 1 0 -1 0]\n",
    ),
    # A cone tip, like 4589: a stud-sized opening that continues as an axle hole.
    "cone.dat": (
        [20, 24, 20],
        [0, 12, 0],
        "0 !LDCAD SNAP_CYL [gender=F] [caps=none] [secs=R 6 6   A 6 6   R 4 12] [slide=true] "
        "[pos=0 24 0]\n",
    ),
    # The same brick with a stud on its -Z side, like 87087.
    "side.dat": (
        [20, 24, 20],
        [0, 12, 0],
        "0 !LDCAD SNAP_CYL [gender=M] [caps=one] [secs=R 6 4]\n"
        "0 !LDCAD SNAP_CYL [gender=M] [caps=one] [secs=R 6 4] [pos=0 10 -10] "
        "[ori=1 0 0 0 0 -1 0 1 0]\n"
        "0 !LDCAD SNAP_CYL [gender=F] [caps=one] [secs=S 6 20] [pos=0 24 0]\n",
    ),
}


@pytest.fixture
def attached(tmp_path, small_library):
    """Like ``build``, for the connected parts above and their shadow metas."""
    shadow = tmp_path / "shadow"
    (shadow / "parts").mkdir(parents=True)
    for name, (extents, offset, metas) in CONNECTED_PARTS.items():
        (small_library / "parts" / name).write_text(box_dat(f"0 Synthetic {name}", extents, offset))
        (shadow / "parts" / name).write_text(metas)

    def run(text, suffix=".ldr", **kwargs):
        path = tmp_path / ("input" + suffix)
        path.write_text(text)
        return import_ldraw(
            path, library=small_library, shadows=[shadow], cache=tmp_path / "cache", **kwargs
        )

    run.library, run.shadow = small_library, shadow
    return run


@pytest.fixture(scope="session")
def sample():
    root = Path(__file__).resolve().parents[1]
    source = root / "tests/data/106-1.mpd"
    if not (root / "data/ldraw/parts").is_dir() or not source.exists():
        pytest.skip("Local LDraw library and 106-1 sample are required")
    return import_ldraw(source, library=root / "data/ldraw", shadows=[root / "data/offLibShadow"])


@pytest.fixture(scope="session")
def baobab():
    """A generated ldraw-nova tree (tests/data, CC-BY-NC, authored by GPT-6 via Codex).

    Its leaf sprays and arch feet interpenetrate, and its 1 x 1 bricks and arches
    sit on single studs at 45 degrees or rolled 16 degrees. The libraries are
    explicit, so LDRAW_DIR cannot change the result.
    """
    root = Path(__file__).resolve().parents[1]
    library, shadow = root / "data/ldraw", root / "data/offLibShadow"
    if not (library / "parts").is_dir() or not (shadow / "parts").is_dir():
        pytest.skip("Local LDraw library and LDCad shadow library are required")
    data = root / "tests/data"
    # The fixed revision fans the sprays apart, turns the caps and the arches
    # (ldraw-nova output/living-arboretum/_work/grow.py, Baobab).
    return SimpleNamespace(
        path=data / "ai-african-baobab.mpd",
        fixed=data / "ai-african-baobab-fixed.mpd",
        library=library,
        shadow=shadow,
    )


@pytest.fixture(scope="session")
def gear_drive(baobab):
    """ldraw-nova's Technic/brick gear drive (examples/gear-drive, LDraw Nova / Mecha example).

    Its 1 x 6 rails stand half a stud off the 6 x 6 base's stud rows, and its
    axles turn in the round holes of 1 x 2 Technic bricks. The fixed revision
    moves the frame onto the outer stud rows.
    """
    data = baobab.path.parent
    return SimpleNamespace(
        path=data / "gear-drive.mpd",
        fixed=data / "gear-drive-fixed.mpd",
        library=baobab.library,
        shadow=baobab.shadow,
    )


@pytest.fixture(scope="session")
def cathedral(baobab):
    """ldraw-nova's grand cathedral: 7,427 parts in 49 sections (CC-BY-NC, Qwen Code).

    Its flying buttresses and west-front bricks stand half a stud off the plaza
    studs, its rose-window round plates sit off their studs, a cross floats and a
    pinnacle sinks into a spire. Tests select sections to stay fast.
    """
    return SimpleNamespace(
        path=baobab.path.parent / "grand-cathedral.mpd",
        library=baobab.library,
        shadow=baobab.shadow,
    )
