"""The debugger's web viewer: MuJoCo Studio showing the session's model and replaying its run.

Studio's ``WebViewer`` runs headless here and the browser renders the scene.
Studio's own ``studio_app.App`` supplies the menus, model tree and visualisation
options. Two plugins of ours replace its stepping and history:

- ``Replay`` (sim side) shows ``Session.view``. It never steps physics: it
  writes the recorded frame for the playback time into the displayed state.
  Studio's ``SimHistory`` cannot stand in for it, because it only records what
  the viewer steps.
- ``ReplayPanel`` (viewer side) is the "Replay" window: verdict, play/pause,
  timeline, speed and the moved parts by source line. It boxes the moved
  parts in red, and a click on one selects it and turns the camera to it.

Studio reloads the browser page for every new model, so a new run of the same
model streams through the state alone.
"""

from __future__ import annotations

import copy
import dataclasses
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import mujoco
import numpy as np
from mujoco.studio import launch_web, messages, plugin, viewer_protocol
from mujoco.studio.app import plugins as studio_app
from mujoco.studio.dear_imgui import dear_imgui as imgui

EMPTY = mujoco.MjSpec().compile()  # Shown without a model: Studio steps only a model.
MOVED_SHOWN = 20  # Moved parts listed in the panel.
# Sim-loop pace. Every sync sends the state, and the viewer runs mj_forward on it
# (9 ms on the 7,427-part cathedral): StepControl's 1 ms, meant for stepping
# physics, kept an idle server at 112 % CPU. Sync at display rate while playing,
# at 10 Hz otherwise, which still answers the panel within 0.1 s.
PACE_PLAYING, PACE_IDLE = 1 / 60, 0.1
HIGHLIGHT = np.array([1.0, 0.15, 0.1, 0.25], dtype=np.float32)  # Translucent red.
HIGHLIGHT_MARGIN = 0.0004  # 1 LDU around a hull, so the box shows outside the part.


@dataclasses.dataclass
class Playback:
    """Where the replay is, in simulated seconds."""

    time: float = 0.0
    playing: bool = False
    speed: float = 1.0

    def advance(self, elapsed, *, end, complete=True):
        """Move on by ``elapsed`` wall-clock seconds, up to ``end``, the last recorded frame.

        At ``end`` it stops, unless the recording is not ``complete``: then it waits there.
        """
        if self.playing:
            self.time = min(self.time + elapsed * self.speed, end)
            self.playing = self.time < end or not complete

    def play(self, *, end):
        if self.time >= end:
            self.time = 0.0
        self.playing = True

    def seek(self, time, *, end):
        self.time, self.playing = min(max(time, 0.0), end), False


@dataclasses.dataclass(frozen=True)
class ReplaySnapshot(messages.Snapshot):
    """What the panel shows: sim to viewer, latest wins."""

    status: str = ""
    end: float = 0.0  # The run's full duration; 0 without a run.
    recorded: float = 0.0  # Up to here so far.
    verdict: float = 0.0
    time: float = 0.0
    playing: bool = False
    speed: float = 1.0
    moved: tuple[str, ...] = ()  # One line per moved part, as listed.
    moved_bodies: tuple[str, ...] = ()  # Their body names, in the same order.


@dataclasses.dataclass(frozen=True)
class ReplayEvent(messages.Event):
    """A panel control: viewer to sim."""

    action: str  # "play", "pause", "seek" or "speed".
    value: float = 0.0


def summary(view, playback):
    """The panel's contents for a session view and a playback position."""
    imported, run = view.imported, view.run
    name = Path(imported.report["source"]).name if imported is not None else ""
    if view.activity:
        status = f"{view.activity.capitalize()}…" + (f" (showing {name})" if name else "")
    elif imported is None:
        status = "No model: import one through the API"
    elif run is None:
        status = f"{name}: imported; hold or check it through the API"
    elif not run.report["numerically_valid"]:
        status = f"{name}: the simulation became unstable at {run.verdict_s:.2f} s"
    elif run.report["holds"]:
        status = f"{name}: holds for {run.report['seconds']:g} s"
    else:
        count = len(run.moved)
        parts = f"{count} part{'s' * (count != 1)}"
        status = f"{name}: crumbles at {run.verdict_s:.2f} s ({parts} moved)"
    if run is None:
        return ReplaySnapshot(status=status, speed=playback.speed)
    moved = [
        f"{part['displacement_m'] * 1000:7.1f} mm  line {part['line']} "
        f"{part['comment'] or part['reference']}"
        for part in run.moved[:MOVED_SHOWN]
    ]
    if len(run.moved) > MOVED_SHOWN:
        moved.append(f"… and {len(run.moved) - MOVED_SHOWN} more")
    return ReplaySnapshot(
        status=status,
        end=run.until_s,
        recorded=run.recording.duration,
        verdict=run.verdict_s,
        time=playback.time,
        playing=playback.playing,
        speed=playback.speed,
        moved=tuple(moved),
        moved_bodies=tuple(body["name"] for body in run.report["moved_bodies"][:MOVED_SHOWN]),
    )


def highlights(model, data, bodies):
    """Red boxes around the collision hulls (group 3) of ``bodies``, as viewer overlays."""
    boxes = []
    for geom in np.flatnonzero(np.isin(model.geom_bodyid, bodies) & (model.geom_group == 3)):
        rotation = data.geom_xmat[geom].reshape(3, 3)
        box = mujoco.MjvGeom()
        mujoco.mjv_initGeom(
            box,
            mujoco.mjtGeom.mjGEOM_BOX,
            model.geom_aabb[geom, 3:] + HIGHLIGHT_MARGIN,
            data.geom_xpos[geom] + rotation @ model.geom_aabb[geom, :3],
            rotation.ravel(),
            HIGHLIGHT,
        )
        boxes.append(box)
    return boxes


def framed(model):
    """A copy of ``model`` whose default camera frames the parts, not the ground plane."""
    view = copy.copy(model)
    parts = view.geom_bodyid > 0
    if parts.any():
        data = mujoco.MjData(view)
        mujoco.mj_kinematics(view, data)
        radius = view.geom_rbound[parts, None]
        low = (data.geom_xpos[parts] - radius).min(axis=0)
        high = (data.geom_xpos[parts] + radius).max(axis=0)
        view.stat.center = (low + high) / 2
        # The default free camera stands 1.5 extents away: the whole diagonal fits.
        view.stat.extent = np.linalg.norm(high - low)
    return view


class Replay(plugin.SimPlugin):
    """Shows ``session.view`` and replays its run; replaces Studio's stepping."""

    def __init__(self, session):
        self.session = session
        self.imported = self.run = None
        self.playback = Playback()
        self._clock = None
        self._sent = 0.0

    @messages.handler
    def on_pre_step(self, event: messages.PreStepEvent) -> None:
        view = self.session.view
        if view.imported is not self.imported:
            self.imported = view.imported
            if view.imported is None:
                self.handle.set_model(EMPTY)
            else:
                # A new source path makes App frame the model; the same one keeps the camera.
                model, source = framed(view.imported.model), view.imported.report["source"]
                self.handle.set_model(model, path=source)
        if view.run is not self.run:
            self.run = view.run
            self.playback = Playback(playing=view.run is not None, speed=self.playback.speed)

    @messages.handler
    def on_step(self, event: messages.StepEvent) -> bool:
        now, run = time.perf_counter(), self.run
        if run is not None and run.recording.times:
            recording = run.recording
            elapsed = now - (self._clock or now)
            self.playback.advance(elapsed, end=recording.duration, complete=recording.complete)
            frame_time, qpos = recording.frame_at(self.playback.time)
            if frame_time != event.data.time:  # The browser computes the poses itself.
                event.data.time, event.data.qpos[:], event.data.qvel[:] = frame_time, qpos, 0
        self._clock = now
        if now - self._sent > 1 / 30:
            self._sent = now
            self.handle.send_to_viewer(summary(self.session.view, self.playback))
        time.sleep(PACE_PLAYING if self.playback.playing else PACE_IDLE)
        return True  # Consumed: nothing else steps.

    @messages.handler
    def on_load_model(self, event: messages.LoadModelEvent) -> bool:
        return True  # App's Reload: an LDraw source is not MJCF; keep the model.

    @messages.handler
    def on_replay(self, event: ReplayEvent) -> bool:
        end = self.run.recording.duration if self.run is not None else 0.0
        if event.action == "play":
            self.playback.play(end=end)
        elif event.action == "pause":
            self.playback.playing = False
        elif event.action == "seek":
            self.playback.seek(event.value, end=end)
        elif event.action == "speed":
            self.playback.speed = event.value
        return True


class ReplayPanel(plugin.ViewerPlugin):
    """The "Replay" window. It only submits widgets; the sim side does the work."""

    def __init__(self, ready):
        self.ready = ready
        self.shown = ReplaySnapshot()
        self.highlight = True

    @messages.handler
    def on_viewer_init(self, event: plugin.ViewerInitEvent) -> None:
        self.ready.set()  # The web server is bound and serving.

    @messages.handler
    def on_summary(self, snapshot: ReplaySnapshot) -> None:
        self.shown = snapshot

    def send(self, action, value=0.0):
        self.viewer.send_to_sim(ReplayEvent(action, value))

    def bodies(self):
        """The viewer model's IDs of the moved bodies."""
        model, kind = self.viewer.model, mujoco.mjtObj.mjOBJ_BODY
        ids = (mujoco.mj_name2id(model, kind, name) for name in self.shown.moved_bodies)
        return [body for body in ids if body > 0]

    @messages.handler
    def on_update(self, _: messages.UpdateEvent) -> None:
        if self.highlight and self.viewer.data is not None:
            model, data = self.viewer.model, self.viewer.data
            self.viewer.extra_geoms.extend(highlights(model, data, self.bodies()))

    def select(self, index):
        """Select a moved part, as clicking it in the scene does, and look at it."""
        body = mujoco.mj_name2id(
            self.viewer.model, mujoco.mjtObj.mjOBJ_BODY, self.shown.moved_bodies[index]
        )
        if body > 0:
            self.viewer.perturb.select = body
            self.viewer.camera.lookat[:] = self.viewer.data.xpos[body]

    @messages.handler
    def on_build_gui(self, _: messages.BuildGuiEvent) -> None:
        shown = self.shown
        width = imgui.GetIO().DisplaySize.x
        imgui.SetNextWindowPos(imgui.Vec2(max(0.0, width - 460), 60), imgui.Cond.FirstUseEver)
        imgui.SetNextWindowSize(imgui.Vec2(440, 0), imgui.Cond.FirstUseEver)
        if imgui.Begin("Replay")[0]:
            imgui.TextWrapped(shown.status)
            if shown.end:
                if imgui.Button("Pause###play" if shown.playing else "Play###play"):
                    self.send("pause" if shown.playing else "play")
                if shown.verdict < shown.end:  # Crumbled: where the check stopped.
                    imgui.SameLine()
                    if imgui.Button("Go to verdict"):
                        self.send("seek", shown.verdict)
                if shown.recorded < shown.end:
                    imgui.SameLine()
                    imgui.TextUnformatted(f"recording {shown.recorded:.2f} of {shown.end:.2f} s")
                changed, value = imgui.SliderFloat(
                    "time", shown.time, 0.0, shown.recorded, "%.2f s"
                )
                if changed:
                    self.send("seek", value)
                changed, value = imgui.SliderFloat("speed", shown.speed, 0.1, 2.0, "%.1fx")
                if changed:
                    self.send("speed", value)
                if shown.moved:
                    imgui.SeparatorText("Moved parts")
                    self.highlight = imgui.Checkbox("Highlight in red", self.highlight)[1]
                    for index, line in enumerate(shown.moved):
                        if imgui.Selectable(f"{line}##moved{index}") and index < len(
                            shown.moved_bodies
                        ):
                            self.select(index)
        imgui.End()


@contextmanager
def launch(session, *, port, private=True, open_browser=False):
    """Serve the viewer of ``session`` on ``port`` while the block runs; yields the Replay.

    ``private`` binds this machine only. Browsers need ``localhost`` or HTTPS, so
    reach a remote viewer through ``ssh -L PORT:localhost:PORT``.
    """
    config = viewer_protocol.ViewerConfig(
        title="ldraw-mujoco", http_port=port, private=private, open_browser=open_browser
    )
    ready, stop, failed = threading.Event(), threading.Event(), []
    replay = Replay(session)

    def loop():
        try:
            plugins = [studio_app.App(), replay, ReplayPanel(ready)]
            with launch_web.launch(config, plugins=plugins) as handle:
                handle.set_model(EMPTY)
                while handle.is_running() and not stop.is_set():
                    handle.sync()
        except BaseException as error:  # Surfaced by launch, or lost with the thread.
            failed.append(error)
        finally:
            ready.set()

    thread = threading.Thread(target=loop, name="ldraw-mujoco-viewer", daemon=True)
    thread.start()
    ready.wait()
    if failed:
        raise failed[0]
    try:
        yield replay
    finally:
        stop.set()
        thread.join(10)
