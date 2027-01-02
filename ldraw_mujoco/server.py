"""The debugger's REST API: the Python API over HTTP, on one shared ``Session``.

Each endpoint takes the Python function's keyword arguments as a JSON body and
returns its report. Paths are on the server's disk. Calls that import a model
(``/import``, ``/support``, ``/check``) replace the session's model; calls that
hold it (``/hold``, ``check``'s hold stage) record the run the viewer replays.
FastAPI serves the schema at ``/openapi.json`` and interactive docs at ``/docs``.
"""

from __future__ import annotations

import importlib.metadata
import sys
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import viewer
from .importer import inspect_ldraw
from .interference import TOLERANCE, interference
from .session import Conflict, Session

Solver = Literal["newton", "cg", "pgs"]  # importer.SOLVERS
LOOPBACK = ("127.0.0.1", "localhost", "::1")


class Model(BaseModel):
    path: Path


class Parts(Model):
    library: Path | None = None  # Else LDRAW_DIR.
    sections: list[str] | None = None  # SECTION or SECTION:ID selectors.


class Overlaps(Parts):
    tolerance: float = TOLERANCE


class Supported(Parts):
    shadows: list[Path] | None = None  # Else LDCAD_SHADOW_LIB; [] for none.


class Imported(Supported):
    solver: Solver = "newton"


class Checked(Imported):
    tolerance: float = TOLERANCE
    seconds: float = 5.0
    all_stages: bool = False
    output_dir: Path | None = None


class Held(BaseModel):
    seconds: float = 5.0
    tolerance: float = 0.002
    settle: float = 0.2


def create_app(session: Session) -> FastAPI:
    app = FastAPI(
        title="ldraw-mujoco",
        version=importlib.metadata.version("ldraw-mujoco"),
        description=__doc__,
    )

    @app.exception_handler(Conflict)
    def conflict(request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    def bad_request(request, error):
        return JSONResponse({"detail": str(error)}, status_code=400)

    for error in (ValueError, OSError, RuntimeError):
        app.add_exception_handler(error, bad_request)

    @app.post("/inspect")
    def inspect(body: Model):
        """inspect_ldraw: the model's part and submodel instance IDs."""
        return inspect_ldraw(body.path)

    @app.post("/interference")
    def overlaps(body: Overlaps):
        """interference: placed parts that interpenetrate, deepest first."""
        return interference(**arguments(body))

    @app.post("/import")
    def import_model(body: Imported):
        """import_ldraw: the import report. The model replaces the session's model."""
        return session.import_ldraw(**arguments(body))

    @app.post("/support")
    def supported(body: Supported):
        """support: the clusters connectors hold together. Replaces the session's model."""
        return session.support(**arguments(body))

    @app.post("/check")
    def checked(body: Checked):
        """check: stage by stage, with fixes. Replaces the model and records its hold."""
        return session.check(**arguments(body))

    @app.post("/hold")
    def held(body: Held):
        """hold on the session's model; a repeated hold returns the stored run."""
        return session.hold(**body.model_dump())

    @app.get("/session")
    def status():
        """The model and run the viewer shows."""
        return session.status()

    @app.post("/reset")
    def reset():
        """Empty the scene: no model, no run."""
        session.reset()
        return session.status()

    return app


def arguments(body):
    """The Python call's arguments: ``path`` first, then the keyword arguments."""
    options = body.model_dump()
    return {"path": options.pop("path"), **options}


def serve(*, host, port, viewer_port, open_browser=False):
    """Serve the REST API on ``port`` and the viewer on ``viewer_port`` until interrupted.

    On a loopback ``host`` both stay private to this machine; any other host
    exposes both, without authentication.
    """
    private = host in LOOPBACK
    if not private:
        print(
            f"ldraw-mujoco: serving on {host}: anyone who reaches port {port} can read files "
            f"on this machine through the API, and port {viewer_port} shows the viewer. Use "
            "it on trusted networks only.",
            file=sys.stderr,
        )
    session = Session()
    try:
        with viewer.launch(
            session, port=viewer_port, private=private, open_browser=open_browser
        ):
            print(
                f"ldraw-mujoco: API http://{host}:{port}/docs, "
                f"viewer http://localhost:{viewer_port}/",
                file=sys.stderr,
            )
            uvicorn.run(create_app(session), host=host, port=port)
    finally:
        session.close()
