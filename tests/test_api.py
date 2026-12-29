import time

import pytest
from fastapi.testclient import TestClient

from pageforge.api import create_app
from pageforge.queue import Limits
from pageforge.settings import Settings

A = {"X-API-Key": "A" * 28}
B = {"X-API-Key": "B" * 28}
KEYS = f"one={A['X-API-Key']},two={B['X-API-Key']}"


def post(client, body=b"first\fsecond", headers=None, name="report.txt"):
    return client.post("/api/jobs", files={"file": (name, body)}, headers=headers or A)


def poll(client, path):
    for _ in range(180):
        obj = client.get(path, headers=A).json()
        if obj["phase"] not in ("queued", "running"):
            return obj
        time.sleep(0.1)
    raise AssertionError("job timeout")


def test_tenant_and_exports(tmp_path):
    with TestClient(create_app(Settings(tmp_path, keys=KEYS, workers=1))) as c:
        assert c.get("/api/jobs").status_code == 401
        assert c.get("/ready").status_code == 200
        r = post(c)
        assert r.status_code == 202
        location = r.headers["Location"]
        assert post(c, name="renamed.txt").json()["reused"]
        assert c.get(location, headers=B).status_code == 404
        assert c.get(location + "/events", headers=B).status_code == 404
        assert c.get(location + "/history", headers=B).status_code == 404
        assert c.get(location + "/pages", headers=B).status_code == 404
        assert c.post(location + "/cancel", headers=B, json={}).status_code == 404
        obj = poll(c, location)
        assert obj["phase"] == "done"
        assert obj["written"] == obj["unit_count"] == 2
        assert "lease" not in obj and "tenant" not in obj
        assert '"phase": "done"' in c.get(location + "/events", headers=A).text
        assert c.get(location + "/pages?after=1", headers=A).json()[0]["body"] == "second"
        data = c.get(location + "/markdown", headers=A)
        assert "first" in data.text and "second" in data.text
        assert data.headers["Content-Disposition"].endswith('.md"')
        assert post(c, headers=B).status_code == 202


def test_unavailable_workers_and_admission(tmp_path):
    cfg = Settings(tmp_path, keys=KEYS, workers=0, limits=Limits(1, 1), max_bytes=128)
    with TestClient(create_app(cfg)) as c:
        assert c.get("/live").status_code == 200 and c.get("/ready").status_code == 503
        key = {**A, "Idempotency-Key": "demo"}
        r = post(c, headers=key)
        assert post(c, b"other", key).status_code == 409
        assert post(c, b"other").status_code == 429
        assert len([p for p in (tmp_path / "inputs").rglob("*") if p.is_file()]) == 1
        assert post(c, headers=key).status_code == 200
        assert post(c, b"z" * 400).status_code == 413
        assert post(c, name="file.exe").status_code == 415
        assert post(c, name="image.png").status_code == 422
        loc = r.headers["Location"]
        assert c.get(loc + "/pages", headers=A).status_code == 409
        assert c.post(loc + "/cancel", headers=A, json={}).json()["phase"] == "cancelled"
        assert c.post(loc + "/retry", headers=A, json={}).json()["phase"] == "queued"


def test_corrupt_input_never_breaks_worker(tmp_path):
    with TestClient(create_app(Settings(tmp_path, keys=KEYS, workers=1))) as c:
        bad = post(c, b"invalid", name="a.pdf")
        failed = poll(c, bad.headers["Location"])
        assert (failed["phase"], failed["error_code"]) == ("failed", "format_mismatch")
        good = post(c, b"ok")
        assert poll(c, good.headers["Location"])["phase"] == "done"


def test_rejects_unsafe_binding(tmp_path):
    with pytest.raises(ValueError):
        create_app(Settings(tmp_path, host="0.0.0.0"))
    with pytest.raises(ValueError):
        create_app(Settings(tmp_path, host="0.0.0.0", keys="a=short"))
