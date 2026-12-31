---
name: pyldraw3
description: Builds, reads, validates and analyses LDraw LEGO CAD files (.ldr, .mpd, .dat) with pyldraw3, the Python package imported as ldraw. Covers installing with uv and setting up the parts library (ldraw download, ldraw generate), generated ldraw.library imports for parts and colours, Piece, Group, Model, Person, Matrix, Vector, Colour and Identity, the LDU coordinate system and rotations, minifigures, MPD submodels, reading and writing models with diagnostics (read_model, load_model, parse_model_result), STEP/ROTSTEP and LPub3D instructions (InstructionBuilder), catalog search, validation, bill of materials and inventory CSV comparison, exact geometry, bounds, studs, connection features, snapping and model inspection, LeoCAD render previews and visual comparison, and the ldraw CLI. Use when code imports ldraw or pyldraw3, or when generating, checking or inspecting LDraw models in Python.
---

# pyldraw3: LDraw models in Python

pyldraw3 reads, builds, validates and analyses LDraw files (`.ldr`, `.mpd`,
`.dat`), the format LEGO CAD tools use. It is a drop-in replacement for the
unmaintained `pyldraw`. The package is `pyldraw3`, the import is `ldraw` and
the command line tool is `ldraw`.

## Setup

```sh
uv add pyldraw3
ldraw download --yes        # LDraw parts library; pin with --version 2018-02
ldraw generate --yes        # builds the ldraw.library.* modules
ldraw stubs                 # optional: IDE autocompletion for generated imports
```

- `ldraw.library.parts...` and `ldraw.library.colours` exist only after
  `ldraw generate`. If those imports fail, or after you switch releases, run
  `download` and `generate` again.
- Each downloaded release is cached separately, and `generate` uses the
  release that is currently configured. Check it with `ldraw config` and
  `ldraw version`.
- `Piece.place` with part codes works without the generated modules. Catalog
  lookups, validation of unknown parts and geometry all need the downloaded
  library.
- **Version:** the docs follow pyldraw3 `main`, version 1.8.0, which was
  unreleased when this skill was built. PyPI's 1.7.0 lacks `ldraw.units`,
  `Matrix.rotation`, `read_inventory`, `compare_inventory`,
  `part_bounding_box`, `part_studs`, `suggested_import`, the BOM CSV/JSON
  helpers and top-level `Config`. Check with `ldraw version`. To use these
  features before the release, run
  `uv add "pyldraw3 @ git+https://github.com/hbmartin/pyldraw3"`.

## Two ways to build

**Keyword-first, with a `Model`** (prefer this in new code):

```python
from ldraw import Matrix, Model, Piece, Vector
from ldraw.units import BRICK_HEIGHT, STUD_PITCH

model = Model(name="first.ldr")
model.add(Piece.place("3001", colour=4))                      # red 2x4 brick
model.add(Piece.place("3005", colour=14,
                      position=Vector(STUD_PITCH, -BRICK_HEIGHT, 0),
                      matrix=Matrix.rotation(y=90)))
model.save("first.ldr")
```

**Classic generated imports and `Group`s**, the style used by the examples:

```python
from ldraw import Group, Identity, Piece, Vector
from ldraw.library.colours import Light_Grey
from ldraw.library.parts.bricks import Brick1X2WithClassicSpaceLogoPattern

group = Group()
Piece(Light_Grey, Vector(-10, -32, -90), Identity(),
      Brick1X2WithClassicSpaceLogoPattern, group)
print(group)          # LDraw text
```

To combine the two, use `Model.from_pieces([...], name=, description=,
author=)`, then `add_group(group)` and `add_submodel(sub, position=...)` for
MPD sections. `Person` (`ldraw.figure`) builds minifigures with `head`,
`torso`, `hips`, arms, legs and hand items, each with a colour and an angle.

## Coordinates and units

- X increases to the right, **Y increases downward** (−Y is up), and Z
  increases toward the front.
- 1 LDU is about 0.4 mm. A stud pitch is 20 LDU, a plate 8 LDU and a brick
  24 LDU (`ldraw.units`).
- Rotate with `Matrix.rotation(x=, y=, z=)`, in degrees by default (use
  `Radians` from `ldraw.geometry` for radians), or chain
  `Identity().rotate(90, YAxis)`. Moving a `Group`'s `position` or `matrix`
  moves every piece in it.

## Read, query and check models

```python
from ldraw import read_model, load_model

model = read_model("model.mpd")              # strict; MPD sections become submodels
for piece in model.pieces:
    print(piece.part, piece.colour, piece.position, model.submodel_for(piece))
model.find_pieces(colour=4, recursive=True)
model.bill_of_materials()                    # counts by part and colour

result = load_model("broken.ldr")            # tolerant: diagnostics, partial model
print(result.valid, [d.message for d in result.diagnostics])
```

- Every object round-trips through `to_ldraw()`. Parse errors give the file
  and the 1-based line number.
- Models compare by identity, so compare their `to_ldraw()` text instead.
- To check files from the shell, use `ldraw validate FILE [--strict]`. Exit
  code 1 means errors, or any warning when `--strict` is set. Unknown parts
  and colours count as errors, and odd matrices and legacy colours as
  warnings.
- Other commands: `ldraw parts search "brick 2 x 4"`, `ldraw parts info 3001`,
  `ldraw bom FILE`, `ldraw inspect FILE` and `ldraw render FILE`. Rendering
  needs LDView or LeoCAD.

## Instructions, inventories and geometry

- `InstructionBuilder(model)` writes `step`, `rotation_step`, `note`,
  camera and callout directives. `model.iter_instruction_steps()` and
  `model.instruction_document()` read them back. pyldraw3 doesn't render
  instruction pages or PDFs.
- To compare a model with a parts list, use `read_inventory("inv.csv")` and
  then `compare_inventory(model, rows)`. Read `.differences` and `.matched`.
- For exact bounds, studs, connection contacts and snapping, use
  `part_bounding_box`, `part_studs`, `inspect_model(model, parts)` and
  `snap_transform`. Contacts are evidence, not proof of a fit.

## Pitfalls

- An `ImportError` from `ldraw.library` almost always means `ldraw generate`
  hasn't run for the configured release.
- Colours: import names from `ldraw.library.colours`, or pass LDraw codes
  (`colour=4`). Inside submodels, colour 16 inherits the placement's colour.
- Unexpected positions usually come from Y being inverted. Make small
  changes and look at the `.ldr` in LDView, LeoCAD or Stud.io often.
- A submodel placed twice counts twice in bills of materials.

## Where to look

- [API by task](references/api-reference.md) maps every exported name to its
  job.
- [CLI](references/docs/cli-index.md) gives the full options and the
  validation rules.
- [Library imports](references/docs/dynamic-imports-index.md) explains the
  import hook, `set_config`, `clean` and the IDE stubs.
- [Visual comparison](references/docs/visual-comparison-index.md) covers
  ranking renders against reference images.
- [Examples](references/docs/examples-index.md) lists the runnable scripts
  for figures, groups, vehicles, dioramas and instructions.

[Documentation](https://hbmartin.github.io/pyldraw3/index.html)

## Topics

- [api-reference](references/api-reference.md) — Find the right pyldraw3 class or function by task: models and pieces, loading, catalog, instructions, geometry, connections, inspection, rendering and setup. · [index](references/docs/api-index.md)
- [cli](references/docs/cli-index.md) — Use the ldraw command line: library setup, geometry and model inspection, previews, validation, instructions and inventory comparison.
- [library-imports](references/docs/dynamic-imports-index.md) — Understand and configure the generated ldraw.library.* modules, the import hook, set_config and clean, and IDE type stubs.
- [visual-comparison](references/docs/visual-comparison-index.md) — Compare renders of a model against reference images, rank LeoCAD camera grids, crop regions and interpret the scores.
- [examples](references/docs/examples-index.md) — Find the example scripts and the two model construction styles they demonstrate.

## Source docs

- [index](references/docs/index.md)
- [index](references/docs/guide-index.md)

Use the numbered contents in long documents to read one section.
