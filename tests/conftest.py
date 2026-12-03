import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

API_KEY = "test-key"
AUTH = {"X-Api-Key": API_KEY}


def write_state(path: Path, **overrides) -> None:
    state = {
        "scheduler_running": True,
        "printers": {
            "lx-ayu": {"state": "idle", "enabled": True, "accepting": True},
            "LQ-Minar": {"state": "idle", "enabled": True, "accepting": True},
        },
        "jobs_active": [],
        "jobs_completed": [],
        "next_job": 42,
        "lp_fail": "",
        "invocations": [],
    }
    state.update(overrides)
    path.write_text(json.dumps(state))


def read_state(path: Path) -> dict:
    return json.loads(path.read_text())


@pytest.fixture
def cups_state(tmp_path, monkeypatch):
    root = tmp_path / "cups"
    root.mkdir()
    path = root / "state.json"
    write_state(path)
    fakes = Path(__file__).resolve().parent / "fakes"
    monkeypatch.setenv("FAKE_CUPS_DIR", str(root))
    monkeypatch.setenv("PATH", str(fakes) + os.pathsep + os.environ.get("PATH", ""))
    return path


def make_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        api_key=API_KEY,
        cups_server="/run/cups/cups.sock",
        max_upload_bytes=20 * 1024 * 1024,
        idempotency_ttl_hours=24,
        data_dir=tmp_path / "data",
        printers_file=REPO / "docker" / "printers.allow",
        lp_timeout_seconds=5,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def make_client(tmp_path, cups_state):
    def _make(**overrides):
        return TestClient(create_app(make_settings(tmp_path, **overrides)))

    return _make


@pytest.fixture
def client(make_client):
    with make_client() as test_client:
        yield test_client


def post_print(
    client,
    *,
    printer="lx-ayu",
    payload=b"\x1b@",
    name="slip.prn",
    title=None,
    key=None,
    headers=None,
):
    hdrs = dict(AUTH)
    if headers:
        hdrs.update(headers)
    if key:
        hdrs["Idempotency-Key"] = key
    data = {"printer": printer}
    if title is not None:
        data["title"] = title
    return client.post(
        "/api/print",
        headers=hdrs,
        data=data,
        files={"file": (name, payload, "application/octet-stream")},
    )
