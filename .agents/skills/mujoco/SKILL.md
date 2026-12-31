---
name: mujoco
description: Writes, simulates, edits and renders MuJoCo physics models in Python (import mujoco) and C/C++, unifying MuJoCo's own agent skills. Covers the MjSpec to MjModel to MjData lifecycle, mj_step, mj_forward, named access and bind(), keyframes, sensors and contact forces, mujoco.batch, rollout, minimize and sysid, mju_* math; procedural modeling with MjSpec (bodies, geoms, joints, sites, attachments with prefixes, actuators and servos, contype/conaffinity, defaults, option and contact tuning); deformables with flexcomp, flex and skin (cables, cloth, shells, FEM soft bodies, plasticity, pinning, make_flex/add_flex); offscreen rendering with mujoco.Renderer, MUJOCO_GL, depth and segmentation, cameras, mjr/mjv and Filament PBR; MuJoCo Studio and Python viewers, plugins, messaging, hot reload, WebViewer; and Dear ImGui/ImPlot panel design for Studio and viewer plugins. Use when building or debugging MuJoCo simulations, MJCF or MjSpec models, renders or viewers.
---

# MuJoCo

This skill merges MuJoCo's own agent skills from `doc/skills` into one:
- Python simulation, sensors and math, plus the manual map, in the source
  docs below.
- MjSpec model editing, deformables, offscreen rendering, MuJoCo Studio
  viewers and plugins, and Dear ImGui panel design, in the topics.

GPU backends (MJX, MJWarp) and CPU-versus-GPU parity checks are not covered.
Links to those upstream skills are left as GitHub links.

## Find the official manual

The bundled skills give code skeletons and gotchas, and they link into the
Sphinx manual (`doc/*.rst`) for the full details. Those links point to GitHub.
To read the manual locally:

- A `pip install mujoco` ships the doc tree at
  `pathlib.Path(mujoco.__file__).parent / 'doc'`. A MuJoCo checkout has it
  under `doc/`.
- For big files such as `XMLreference.rst` or `APIreference/functions.rst`,
  grep for the literal anchor, for example `.. _sensor-contact:` or
  `.. _mj_step:`.
- Online, `doc/<path>.rst` is published as
  `https://mujoco.readthedocs.io/en/stable/<path>.html`, with the anchor in
  lowercase (`#sensor-contact`). Use `/en/latest/` for unreleased chapters such
  as `studio/`.
- Before writing a model from scratch, look at the canonical examples: the
  repo's `model/` (`humanoid/`, `car/`, `flex/`, `tendon_arm/`, and so on),
  the single-feature fixtures in `test/**/testdata/`, and MuJoCo Menagerie for
  ready-made robots. See [README](references/docs/README.md).

## Lifecycle in one look

```python
import mujoco

spec = mujoco.MjSpec()                      # or MjSpec.from_file('model.xml')
body = spec.worldbody.add_body(name='pendulum', pos=[0, 0, 1])
body.add_geom(type=mujoco.mjtGeom.mjGEOM_SPHERE, size=[0.1])
body.add_joint(name='hinge', type=mujoco.mjtJoint.mjJNT_HINGE, axis=[0, 1, 0])

model = spec.compile()                      # MjSpec -> MjModel
data = mujoco.MjData(model)                 # simulation state
mujoco.mj_forward(model, data)              # kinematics and sensors at t = 0
data.joint('hinge').qpos = 0.5             # named access is writable
for _ in range(1000):
  mujoco.mj_step(model, data)               # set data.ctrl here if actuated
angle = data.joint('hinge').qpos.copy()     # views: copy before storing
```

After structural edits, call `model, data = spec.recompile(model, data)` and
always reassign the result. To load a compiled model directly, use
`mujoco.MjModel.from_xml_path(path)`.

## Rules the source skills flag

- Look elements up with **named access** (`data.body('torso').xpos`) or
  **`model.bind(el)` / `data.bind(el)`**. Never use `mj_name2id` or raw
  integer indexing in Python. Write through bind with `.set('qpos', v)`.
- dm_control and PyMJCF patterns such as `find_body` and `physics.named`, and
  old calls such as `mujoco.load_model_from_path`, don't exist in MuJoCo 3.x.
- Named access returns **views**, so call `.copy()` before storing history.
- Computed fields like `xpos`, `xmat` and `xquat` are read-only outputs. Change
  `qpos` or `ctrl`, then call `mj_forward` or `mj_step`.
- Use declarative `<contact>` or `touch` sensors for observations. Don't read
  `data.contact`, whose size and order change every step.
- Quaternions are scalar-first `[w, x, y, z]`, while SciPy and ROS are
  scalar-last. +Z is up, and `compiler/angle` defaults to degrees.
- `implicitfast` is the recommended integrator. If energy grows (enable it
  with `mjENBL_ENERGY`), check the timestep, initial penetrations and inertias
  before stiffening contacts.
- Each element type needs unique names. Give only one orientation (`quat`,
  `euler`, `axisangle`, `xyaxes` or `zaxis`) per element.

## Where to look

- **Stepping, state, sensors, keyframes, integrators, `mju_*` math,
  `mujoco.batch`, rollout, minimize and sysid:**
  [python-SKILL](references/docs/python-SKILL.md).
- **Building or changing models in code** (attachments, actuators, collision
  bitmasks, defaults, solver and contact tuning):
  [spec-editing](references/docs/spec_editing-SKILL.md).
- **Ropes, cloth, shells and soft bodies:**
  [deformables-modeling](references/docs/deformables-SKILL.md). For
  choosing a formulation by accuracy and cost, see
  [flex-benchmarks](references/docs/deformables-references-benchmarks.md).
- **Images, depth, segmentation, headless `MUJOCO_GL`, cameras and Filament
  PBR:** [rendering](references/docs/rendering-SKILL.md).
- **Interactive viewers, Studio apps, plugins, hot reload and WebViewer:**
  [studio](references/docs/studio-SKILL.md). For their Dear ImGui panels, see
  [gui](references/docs/gui-SKILL.md).

Each bundled document starts with its original frontmatter. It may mention
sibling skills by their old names, such as `mujoco-rendering`. Those sibling
skills are the topics listed above.

mujoco `b4fbedb5801e` (2026-12-28)

## Topics

- [spec-editing](references/docs/spec_editing-SKILL.md) — Build and modify models with MjSpec: hierarchies, attachments, deletion and recompilation, actuators, collision filtering, defaults and solver tuning.
- [rendering](references/docs/rendering-SKILL.md) — Render offscreen RGB, depth and segmentation images in Python or C++, set up headless contexts and cameras, and use Filament PBR.

### deformables

- [deformables-modeling](references/docs/deformables-SKILL.md) — Choose flex dimension and DOF, deformation models and integrators, MJCF recipes for rods, cloth and solids, pinning, collisions and Python MjSpec flexes.
- [flex-benchmarks](references/docs/deformables-references-benchmarks.md) — Compare flex formulations on accuracy versus cost: bending, torsion, contact, locking, damping, integrator stability and self-collision.

### studio-and-viewers

- [studio](references/docs/studio-SKILL.md) — Launch Studio and Python viewers, use decoupled sim and viewer threads, Snapshot and Event messaging, plugins, hot reload and WebViewer.
- [gui](references/docs/gui-SKILL.md) — Design Dear ImGui and ImPlot panels for Studio and viewer plugins: naming, decoupling, widgets, ID stack, virtualization and layout.

## Source docs

- [README](references/docs/README.md)
- [SKILL](references/docs/python-SKILL.md)

Use the numbered contents in long documents to read one section.
