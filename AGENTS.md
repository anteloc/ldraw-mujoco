# Working in ldraw-mujoco

Build small, idiomatic Python tools for importing LDraw geometry into MuJoCo.
Keep the code intuitive and lean. Prefer existing packages over new parsers,
mesh algorithms or physics engines. Explain assumptions and leave useful
continuation notes when behavior or scope changes. Ask for guidance when a
physical modeling decision cannot be resolved from the task and evidence.

## Golden Rules (MANDATORY)

Always honour these when coding, documenting and, in general, on everything you will be producing here:

- **MAIN RULE: "works" beats everything else!**
- **KISS:** keep things simple, but not simplistic!
- **DO NOT reinvent the wheel!**
    - Follow **best practices**, in all analysis, design, implementation, testing and documenting.
    - **Ask** for **guidance** if in doubt.
- Make coding and documentation **intuitive:**
    - So **familiar** it's easy to **learn**.
    - So **simple** it's easy to **understand**.
    - So **idiomatic** it shows **how it's done**.
    - So **lean** there is **just what's needed**, no more no less.
- **Annotated for agents to follow:** code should be its own documentation as much as possible, add comments for agents only when required.
- **Documentation** should be tailored to its audience, be it either **human coders** or **agents**, so **adapt your writing style** accordingly.
- **Favor installing** well-known, battle-tested **python packages** vs implementing ad-hoc solutions for common scenarios.


## Current workflow

1. `uv sync --locked` installs the pinned environment.
2. `uv run python examples/106-1.py` reproduces the sample and inspection views.
3. `uv run pytest -q` checks IDs, selection, body boundaries, geometry and XML round-tripping.
   The `integration` tests need `data/ldraw` and `data/offLibShadow`; they pass
   those libraries explicitly, so `LDRAW_DIR` cannot change their results.
   `data/ldraw` is the official LDraw library, needed only for development and
   tests; git ignores it. The tool itself has no default library or shadow:
   callers pass `--library`/`--shadow` or set `LDRAW_DIR`/`LDCAD_SHADOW_LIB`.
4. `uv run ruff check .` checks maintained code. Source data is excluded.
5. `uv sync --locked --extra debugger` adds the debugger server
   (`ldraw-mujoco serve`); without it, its tests skip.

The command line is the agent tool: `ldraw-mujoco check` finds a model's
defects stage by stage, `interference` runs its first stage alone, and
`inspect` lists the instance IDs that `--section` selects. In Python, build
models with `import_ldraw()` and check them once, headless, with `hold()`. Use
native MuJoCo APIs after compilation. Keep parsing/geometry, physics
construction and checking separate; no second backend.

## Conventions that must stay explicit

- LDraw is Y-down; 1 LDU is 0.0004 m. Convert with `(x, z, -y)`, a proper
  rotation, not `(x, -z, -y)`, which reflects the model.
- pyldraw3 owns record parsing, MPD expansion, inherited placement colors and
  shadow loading. Consume its parsed objects and geometry/metadata APIs;
  do not write an independent parser or manually parse original library DATs.
- Model sections organize CAD sources. They do not prove physical connections.
  DAT subparts/primitives are geometry, not independently moving bricks.
- IDs are zero-based type-1 placement paths from the full input: `0/46/1`.
  `root` is the input container. Preserve IDs across selection and parts mode;
  source/dependency hashes scope IDs to a source revision. Use `inspect` to list
  IDs before conversion. Every placed part and submodel is identified.
- Repeat `--section SECTION[:ID]` for a union of specific submodel instances.
  A name alone must match exactly one placed instance; repeats require `section:id`.
  Check that the name matches the instance. Reject bare IDs and list qualified
  selectors in ambiguity errors. Keep raw path IDs in inventories and reports.
  Preserve full-input transforms, inherited colors and BFC ownership.
- Each physical DAT occurrence gets its own body; geometric
  subparts/primitives stay inside it. Sections never weld or attach parts:
  model and submodel instances are containers with IDs but no physics body.
  Welding by section was removed because it hid falling and clashing parts; do
  not restore grouping modes or per-instance overrides without measuring.
- Attachment follows only
  contacts pyldraw3 confirms (`connections.py`). Studs, tyres and axles in axle
  holes nest a body without a joint; pins, clips and hinge fingers give hinges,
  free generic connectors ball joints; joint loops give `connect` equalities
  plus excludes. Rigid links go first, so rigid clusters are exact. Use the pinned
  pyldraw3 fork's public `inspect_model` and `connection_contacts` APIs.
  Keep matching rules in the fork. Matching tolerates 0.5 LDU of CAD rounding.
  LDCad `slide` is ignored.
- Joint friction is one uncalibrated torque (`JOINT_FRICTION`, 0.01 N·m) and
  must stay a hard constraint (`solimpfriction` 0.9999), or held poses creep.
- The hold check is the one stability workflow: settle (0.2 s), then stop at
  the first body that moves beyond the tolerance (2 mm) within the duration
  (5 s). Run it once, headless. Never step large scenes in
  `mujoco.viewer.launch`: it runs physics continuously, even when paused.
  `--solver cg` suits thousands of touching individual parts; Newton the rest.
- `check` is the debugging workflow for generated models (ldraw-nova): stage
  by stage, interference and support (every part its own body; misaligned,
  floating, loose or grounded clusters), then a strict hold (from the ground, no
  settle window) only when both pass. Reports name parts by ID, source line and
  `0 //` comment, and `fixes` gives each hint as a move in LDU in the edit
  line's own coordinates, where agents edit LDraw lines. Pass the libraries a
  model was built with.
- `interference` measures exact LDraw surfaces, studs included, with libigl's
  winding-number signed distance; never collision hulls, which fill cavities.
  Touching faces and seated studs measure zero; 0.5 LDU is CAD rounding.
- Keep affine source transforms in mesh vertices. Never turn scale/shear into
  a quaternion silently. Preserve BFC winding and mirrored transforms.
- Visual surfaces have zero mass and no contacts. Group 3 geoms are collision
  hulls and the sole source of inferred mass/inertia; group 0 is visual.
- Hulls omit stud primitives (pyldraw3's `stud` file-stem rule) and fill
  cavities; CAD interpenetrations (pins, clips, minifig joints) can still
  overlap. Hull contacts use multiccd and a 0.2 mm margin so flat faces rest on
  each other. Parts held together by connectors (one body tree) whose hulls
  overlap more than 0.2 mm at import do not collide (meshing gears); loose
  parts keep such contacts, which may be their only support. Gears do not mesh. Density, friction and the margin are assumptions. Mated studs
  hold rigidly in any orientation, SNOT included, and never break; a stud
  without a confirmed mate gives no interlock. Numerical success does not
  prove attachment strength or real-world stability.
- The debugger (extra `debugger`) is a secondary way in, for a user who
  watches. `serve` runs a REST API (`server.py`, port 9876) whose endpoints
  mirror the Python API's names, arguments and reports, and MuJoCo Studio's
  web viewer (`viewer.py`, port 8080). One `session.Session` holds one model
  and its hold run; keep it free of web dependencies. A run is simulated once
  per model and hold arguments (MuJoCo is deterministic), recorded on past a
  failing verdict to the full duration, and only replayed: the viewer never
  steps physics (`Replay` consumes Studio's `StepEvent`). Send a model to
  `set_model` only when it changes (it reloads the browser page), and keep the
  sim loop paced: the viewer runs `mj_forward` on every synced state.
- Shadow coverage/warnings are separate from solid geometry completeness.
  Do not treat attachments as calibrated joints or clutch forces.

## Files and evidence

Keep original `data/` and source libraries unchanged. The importer writes its
read-through index to the user's cache folder (`library.CACHE`, platformdirs;
tests use a temporary one); generated scenes and evidence go in `output/`.
There must be no imports or runtime paths into neighboring projects.

When changing geometry or physics, render the affected models (ldraw-xray) and open the images;
check the whole model and affected assemblies. Retain reports for the exact
exported artifact.

Keep README CLI examples, `docs/architecture.md` and the agent skill
`skills/ldraw-mujoco/SKILL.md` aligned with behavior.
Preserve source authors/licenses and the existing repository license files.
