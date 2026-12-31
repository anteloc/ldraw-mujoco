# Find pyldraw3 APIs by task

`references/docs/api-index.md` lists every name in `ldraw.__all__`
alphabetically, one section each, so all of them import from `ldraw`. Use
this map to pick a name, then open its section.

## Build models

- **`Piece`**: one placed part (colour, position, matrix, part). Prefer the
  keyword-first `Piece.place("3001", colour=4, position=..., matrix=...)` in
  new code. The positional form `Piece(colour, Vector, matrix, part, group)`
  also works.
- **`Group`**: pieces that share a `position` and `matrix`. Use `add_piece`,
  `remove_piece` and `copy`, or pass `group=` to `Piece`.
- **`Model`**: a document. Build it with `from_pieces`, `add`, `add_group`,
  `add_submodel` (MPD sections) and `set_header`. Query it with
  `find_pieces(part=, colour=, recursive=)`, `iter_pieces` and
  `iter_occurrences`. Use `bill_of_materials` for counts and `save` or
  `to_ldraw` for output. Models compare by identity, so compare their content
  with `m1.to_ldraw() == m2.to_ldraw()`.
- **`Person`**: minifigure builders (`head`, `torso`, `left_arm(colour,
  angle)` and so on).
- **Geometry:** `Vector`, `Matrix.rotation(x=, y=, z=)`, `Identity()` and
  `XAxis`/`YAxis`/`ZAxis`. Units: `STUD_PITCH = 20`, `PLATE_HEIGHT = 8`,
  `BRICK_HEIGHT = 24`, `LDU_TO_MM = 0.4`. −Y is up.

## Load and validate files

| Need | Use |
| --- | --- |
| Strict read, raising on errors | `read_model(path) -> Model` and `parse_model(text, name=)` |
| Tolerant read with diagnostics and a partial model | `load_model(path, parts=, tolerant=True) -> ModelLoadResult` and `parse_model_result(text, ...)` |
| Issues in line order | `iter_ldr_issues(path_or_result, parts=)`, which yields `Diagnostic` (alias `ValidationIssue`) |

`ModelLoadResult` exposes `model`, `diagnostics`, `complete`, `valid` and
`analyze()`. Unknown parts and colours are only reported when `parts=` is
passed.

## Library, catalog and setup

- `LDrawSession().load()` returns `Parts`. A session also has `open_model`,
  `load_model`, `prepare_catalog` and `rebuild_index`.
- `ensure_library(config, version=)` downloads, generates and indexes as
  needed, returning an `LDrawSession`. Lower-level steps are `download`,
  `generate`, `prepare_catalog`, `inspect_library` and `discover_libraries`.
- `Parts` lookups: `get_entry_by_description`, `get_entry_by_code`,
  `description_for`, `entries_by_category` and colour tables.
  `PartsCatalog.search` does free-text search.
- To turn a catalog entry into code, use `suggested_import(entry)`,
  `module_path(entry)` and `symbol_name(entry)`. How the generated imports
  work is covered in `references/docs/dynamic-imports-index.md`.

## Bills of materials and inventories

`bill_of_materials(model, parts=)` returns `BomRow`s, expanding submodels and
resolving colour 16. Export them with `ldraw.bom.rows_to_csv` or
`rows_to_json`. To check against a parts list, use
`read_inventory(csv, columns=, colour_map=)` and then
`compare_inventory(model, rows, part_aliases=, parts=)`, which returns an
`InventoryComparison` with `differences` and `matched`.
`comparison_to_csv` writes the result.

## Instructions

`InstructionBuilder(model)` adds `note`, `step`, `rotation_step`,
`set_camera`, and the context managers `callout`, `multi_step` and `ignore`.
`model.instruction_document(parts=)` returns sections and steps
(`added_bill_of_materials`, `cumulative_occurrences`). Check it with
`iter_instruction_issues(document)`.

## Geometry, inspection and connections

- **Bounds:** `part_bounding_box(parts, code)`, `model_bounds(model, parts)`
  and `bounds_gap`, all returning a `BoundingBox` in LDU.
- **Studs:** `part_studs(parts, code)` returns `StudReference`s, filtered
  with `is_top_stud`.
- **Inspection:** `inspect_model(model, parts)` returns a `ModelInspection`
  with bounds, occurrences, `stud_contacts`, `connection_contacts`,
  `connection_graphs`, `snap_candidates`, `contact_gaps` and `complete`.
  `analyze_model(model, parts=)` returns a `ModelAnalysis` that combines
  occurrences, summary, BOM, steps and diagnostics in one pass.
- **Connections:** `ConnectionFeature`, `connections_compatible(a, b)`,
  `snap_transform(moving, target)`, `connection_residual`, and the
  `ConnectionKind`, `ConnectionStatus` and `ConnectionFreedom` enums.
  Contacts carry confidence tiers, so treat them as evidence, not proof.

## Rendering

`render_capabilities()` lists the backends (`LDVIEW`, `LEOCAD`). `render_preview(source, view=RenderView.ISOMETRIC, size=,
backend=, output=)` renders one PNG with a content-addressed cache, using the
views `FRONT`, `ISOMETRIC` and `TOP`. For comparing renders with reference
images, see `references/docs/visual-comparison-index.md`.

Setup and catalog functions accept `on_progress=` and
`cancellation=CancellationToken()`.

## Source docs

- `references/docs/api-index.md`
