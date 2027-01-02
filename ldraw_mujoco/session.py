"""One model in memory and its recorded hold run: the debugger's shared state.

The debugger server (``server.py``) answers agents through a ``Session`` and its
viewer (``viewer.py``) shows ``Session.view``. Methods are named like the Python
API and return the same reports; each import replaces the model, each hold
records a run. A run is simulated once: MuJoCo is deterministic, so a repeated
``hold`` with the same arguments returns the stored run, and the viewer only
replays its recording. A new import, or ``reset``, drops it.

``hold`` stops at the first part that moves, a few millimetres into a fall. So
after a failing hold the session keeps stepping the same run in the background,
up to the full duration, and the replay shows the collapse. The verdict and the
report are hold's own; a new operation stops that recording.
"""

from __future__ import annotations

import bisect
import dataclasses
import threading
from contextlib import contextmanager

import mujoco
import numpy as np

from .checks import check, parts_by_body
from .importer import ImportedModel, import_ldraw
from .simulation import _warnings, hold
from .support import support


class Conflict(Exception):
    """The session cannot do this now: it is busy, or has no model."""


class Recording:
    """A hold run every 10 ms of simulated time: ``times`` and ``qpos`` frames.

    Called by ``hold`` as its ``record`` callback. ``data`` is the run's live
    ``MjData``, from which the background recording continues; ``complete`` once
    no frames will follow. Frames are only appended, so other threads read them
    without locks.
    """

    def __init__(self):
        self.times, self.qpos, self.data = [], [], None
        self.complete = False

    def __call__(self, data):
        self.qpos.append(data.qpos.copy())  # Before times: readers index by len(times).
        self.times.append(float(data.time))
        self.data = data

    @property
    def duration(self):
        return self.times[-1] if self.times else 0.0

    def frame_at(self, time):
        """The last frame at or before ``time``: (time, qpos)."""
        count = len(self.times)
        index = max(0, bisect.bisect_right(self.times, time, hi=count) - 1)
        return self.times[index], self.qpos[index]


@dataclasses.dataclass(frozen=True)
class Run:
    """A hold run: hold's report, its recording and the moved parts by line."""

    report: dict
    recording: Recording
    moved: list
    until_s: float  # The recording's full duration.
    key: tuple | None = None  # hold's arguments, to replay a repeated hold.

    @property
    def verdict_s(self):
        return self.report["settle_s"] + self.report["held_s"]


@dataclasses.dataclass(frozen=True)
class View:
    """What the viewer shows; replaced whole, so it is read without locks."""

    imported: ImportedModel | None = None
    run: Run | None = None
    activity: str = ""  # The running operation, e.g. "importing"; "" when idle.


class Session:
    def __init__(self):
        self.view = View()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._recorder = None

    def import_ldraw(self, path, **options) -> dict:
        """``import_ldraw``: the model replaces the current one. Returns its report."""
        with self._operation("importing"):
            return self._import(path, **options).report

    def support(self, path, *, library=None, shadows=None, sections=None, cache=None) -> dict:
        """``support`` on a new import, which replaces the current model."""
        with self._operation("checking support"):
            imported = self._import(
                path, library=library, shadows=shadows, sections=sections, cache=cache
            )
            return support(
                path,
                library=library,
                shadows=shadows,
                sections=sections,
                cache=cache,
                imported=imported,
            )

    def check(
        self, path, *, library=None, shadows=None, sections=None, cache=None, solver="newton",
        **options,
    ) -> dict:
        """``check`` on a new import, which replaces the current model; records its hold stage."""
        with self._operation("checking"):
            imported = self._import(
                path, library=library, shadows=shadows, sections=sections, cache=cache,
                solver=solver,
            )
            recording = Recording()
            report = check(
                path,
                library=library,
                shadows=shadows,
                sections=sections,
                cache=cache,
                solver=solver,
                imported=imported,
                record=recording,
                **options,
            )
            if held := report["stages"].get("hold"):
                self._record(Run(held, recording, held["moved_parts"], held["seconds"]))
            return report

    def hold(self, *, seconds=5.0, tolerance=0.002, settle=0.2) -> dict:
        """``hold`` on the current model, simulated once per set of arguments."""
        key = (seconds, tolerance, settle)
        with self._operation("holding"):
            imported, run = self.view.imported, self.view.run
            if imported is None:
                raise Conflict("No model: import one first")
            if run is not None and run.key == key:
                return run.report
            self._stop_recording()
            recording = Recording()
            _, report = hold(
                imported.model, seconds=seconds, tolerance=tolerance, settle=settle,
                record=recording,
            )
            parts = parts_by_body(imported.report)
            moved = [
                parts[body["name"]] | {"displacement_m": body["displacement_m"]}
                for body in report["moved_bodies"]
            ]
            self._record(Run(report, recording, moved, settle + seconds, key))
            return report

    def reset(self):
        """Empty the scene: no model, no run."""
        with self._operation("resetting"):
            self._stop_recording()
            self.view = View(activity=self.view.activity)

    def status(self) -> dict:
        """The model and run the viewer shows, in brief."""
        view = self.view
        imported, run, activity = view.imported, view.run, view.activity
        report = imported.report if imported is not None else {}
        return {
            "source": report.get("source"),
            "selected_instances": report.get("selected_instances"),
            "nbody": report.get("nbody"),
            "activity": activity or None,
            "run": None
            if run is None
            else {
                "holds": run.report["holds"],
                "verdict_s": run.verdict_s,
                "recorded_s": run.recording.duration,
                "until_s": run.until_s,
                "moved_parts": run.moved,
            },
        }

    def wait(self):
        """Wait until the background recording of the current run is complete."""
        if self._recorder is not None:
            self._recorder.join()

    def close(self):
        self._stop_recording()

    @contextmanager
    def _operation(self, activity):
        if not self._lock.acquire(blocking=False):
            raise Conflict(f"The session is busy {self.view.activity}; try again later")
        self.view = dataclasses.replace(self.view, activity=activity)
        try:
            yield
        finally:
            self.view = dataclasses.replace(self.view, activity="")
            self._lock.release()

    def _import(self, path, **options):
        self._stop_recording()
        imported = import_ldraw(path, **options)
        self.view = View(imported=imported, activity=self.view.activity)
        return imported

    def _record(self, run):
        """Show ``run``; if it stopped early, record the rest in the background."""
        self.view = dataclasses.replace(self.view, run=run)
        data = run.recording.data
        if data is not None and run.recording.duration < run.until_s and not _warnings(data):
            self._recorder = threading.Thread(
                target=self._continue, args=(run,), name="ldraw-mujoco-recording", daemon=True
            )
            self._recorder.start()
        else:
            run.recording.complete = True

    def _continue(self, run):
        model, recording = self.view.imported.model, run.recording
        data, timestep = recording.data, model.opt.timestep
        chunk = max(1, round(0.01 / timestep))
        steps = round((run.until_s - data.time) / timestep)
        try:
            for done in range(0, steps, chunk):
                if self._stop.is_set():
                    return
                mujoco.mj_step(model, data, nstep=min(chunk, steps - done))
                if _warnings(data) or not np.isfinite(data.qpos).all():
                    return
                recording(data)
        finally:
            recording.complete = True

    def _stop_recording(self):
        if self._recorder is not None:
            self._stop.set()
            self._recorder.join()
            self._stop.clear()
            self._recorder = None
