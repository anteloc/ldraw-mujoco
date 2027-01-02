"""The debugger's REST API: the Python API over HTTP, on one shared session."""

import json
import sys

import pytest

import ldraw_mujoco
from ldraw_mujoco import inspect_ldraw, interference
from ldraw_mujoco.cli import main
from ldraw_mujoco.session import Conflict, Session

IDENTITY = "1 0 0 0 1 0 0 0 1"
# As in test_check.py: without shadows nothing attaches, so the upper plate falls.
OVERHANG = f"1 4 0 0 0 {IDENTITY} long.dat\n1 1 40 -8 0 {IDENTITY} long.dat\n"


@pytest.fixture
def server():
    for module in ("fastapi", "mujoco.studio"):
        pytest.importorskip(module, reason="needs the debugger extra")
    import ldraw_mujoco.server as server

    return server


@pytest.fixture
def client(server):
    from fastapi.testclient import TestClient

    session = Session()
    with TestClient(server.create_app(session)) as client:
        client.session = session
        yield client
    session.close()


@pytest.fixture
def body(tmp_path, attached):
    path = tmp_path / "input.ldr"
    path.write_text(OVERHANG)
    return {"path": str(path), "library": str(attached.library), "shadows": []}


def as_json(report):
    return json.loads(json.dumps(report))


def test_inspect_and_interference_match_the_python_api(client, body):
    inventory = client.post("/inspect", json={"path": body["path"]})
    assert inventory.status_code == 200
    assert inventory.json() == as_json(inspect_ldraw(body["path"]))
    pairs = client.post("/interference", json={"path": body["path"], "library": body["library"]})
    assert pairs.json() == as_json(interference(body["path"], library=body["library"]))
    assert client.get("/session").json()["source"] is None  # Neither imports a model.


def test_import_shows_the_model(client, body):
    report = client.post("/import", json=body).json()
    status = client.get("/session").json()
    assert status["source"] == report["source"] and status["nbody"] == report["nbody"]
    assert status["run"] is None


def test_hold_records_a_run_of_the_imported_model(client, body):
    client.post("/import", json=body)
    report = client.post("/hold", json={"seconds": 1, "settle": 0}).json()
    assert not report["holds"]
    run = client.get("/session").json()["run"]
    assert run["verdict_s"] == pytest.approx(report["held_s"])
    assert 2 in {part["line"] for part in run["moved_parts"]}


def test_check_and_support_show_their_model(client, body):
    report = client.post("/check", json=body | {"seconds": 0.5}).json()
    assert report["failed_stage"] == "hold"
    assert client.get("/session").json()["run"]["holds"] is False
    clusters = client.post("/support", json=body).json()["clusters"]
    assert len(clusters) == 2
    assert client.get("/session").json()["run"] is None  # A new import drops the run.


def test_reset_empties_the_session(client, body):
    client.post("/import", json=body)
    assert client.post("/reset").json() == Session().status()


def test_bad_input_is_a_400_with_the_message(client, body):
    response = client.post("/import", json=body | {"path": "missing.ldr"})
    assert response.status_code == 400 and "missing.ldr" in response.json()["detail"]


def test_conflicts_are_409(client, body, monkeypatch):
    assert client.post("/hold", json={}).status_code == 409  # No model yet.

    def busy(**options):
        raise Conflict("The session is busy checking; try again later")

    monkeypatch.setattr(client.session, "hold", busy)
    response = client.post("/hold", json={})
    assert response.status_code == 409 and "busy" in response.json()["detail"]


def test_the_openapi_schema_lists_every_endpoint(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert set(paths) == {
        "/inspect",
        "/interference",
        "/import",
        "/support",
        "/check",
        "/hold",
        "/session",
        "/reset",
    }


def test_serve_starts_the_server(server, monkeypatch):
    calls = []
    monkeypatch.setattr(server, "serve", lambda **options: calls.append(options))
    assert main(["serve", "--port", "1234", "--open"]) == 0
    assert calls == [{"host": "127.0.0.1", "port": 1234, "viewer_port": 8080, "open_browser": True}]


def test_serve_without_the_debugger_extra_says_how_to_install_it(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "ldraw_mujoco.server", None)
    monkeypatch.delattr(ldraw_mujoco, "server", raising=False)
    assert main(["serve"]) == 1
    assert "ldraw-mujoco[debugger]" in capsys.readouterr().err
