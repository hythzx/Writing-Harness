import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from backend import app as web
from backend.storage import Store

prefix = "/api/v1"
payload = dict(
    mode="generate", sources=[dict(source_id="s", text="<script>私有原文</script>")]
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("WH_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("WH_PASSWORD", "only-for-testing")
    web.attempts.clear()
    with TestClient(
        web.app, base_url=web.origin + prefix, headers={"origin": web.origin}
    ) as c:
        assert c.get("runs").status_code == 401
        x = c.post("auth/login", json=dict(password="only-for-testing"))
        assert c.post("runs", json=payload).status_code == 403
        c.headers["X-CSRF-Token"] = x.json()["csrf"]
        yield c


def test_run(client):
    c = client

    def submit(data):
        return c.post("runs", json=data, headers={"Idempotency-Key": "once"})

    a = submit(payload)
    assert a.status_code == 202
    assert submit(payload).json()["run_id"] == a.json()["run_id"]
    assert submit(dict(payload, intent="另写")).status_code == 409
    path = "runs/" + a.json()["run_id"]
    events = c.get(path + "/events", headers={"Last-Event-ID": "3"}).text
    assert (
        events.startswith("id: 4\n")
        and "run.finished" in events
        and "私有原文" not in events
    )
    assert c.get(path + "/result").json()["text"] == payload["sources"][0]["text"]
    assert (
        c.post(path + "/revisions", json={"content": "修订"}).json()[
            "validation_status"
        ]
        == "unverified"
    )
    assert c.get(path).json()["revisions"][0]["content"] == "修订"
    assert c.post(path + "/cancel").json()["status"] == "succeeded"
    assert c.delete(path).status_code == 200
    assert c.get(path).status_code == 404
    assert c.get("runs").json()["total"] == 0


def test_version(client):
    c = client
    v = c.get("models/light").json()
    assert c.patch("models/light", json=dict(v, enabled=False)).status_code == 200
    assert c.patch("models/light", json=v).status_code == 409
    assert len(c.get("models/light/versions").json()) == 2
    assert c.patch("profiles/news", json=dict(version=1)).status_code == 403
    assert (
        c.post(
            "providers", json=dict(id="x", name="bad", credential_ref="secret-value")
        ).status_code
        == 422
    )
    assert "secret-value" not in c.get("providers").text
    assert c.get("openapi.json").status_code == 200
    assert c.post("auth/logout").status_code == 200
    assert c.get("settings").status_code == 401


def test_cancel(client):
    i = client.post("runs", json=payload).json()["run_id"]
    path = "runs/" + i
    client.post(path + "/cancel")
    assert "run.cancelled" in client.get(path + "/events").text
    assert client.get(path).json()["status"] == "cancelled"


def test_restart(tmp_path):
    path = str(tmp_path / "data.db")
    s = Store(path)
    with s.db:
        s.db.execute(
            "insert into runs(id,status,retention) values('one','running','metadata_only')"
        )
        s.db.execute("insert into assets values('one',null,'{}')")
    s.close()
    s = Store(path)
    assert "interrupted" in s.one("select summary from runs")[0]
    with s.db:
        s.db.execute("update assets set expires=?", (time.time() - 1,))
    assert s.asset("one") is None
    with s.db:
        s.clean()
    assert not s.one("select 1 from assets")
    with sqlite3.connect(tmp_path / "copy.db") as copy:
        s.db.backup(copy)
    s.close()
    restored = Store(str(tmp_path / "copy.db"))
    assert restored.one("select status from runs")[0] == "failed"
    assert restored.settings()["version"] == 1
    restored.close()


def test_snapshot_limit_retry(client):
    c = client
    assert c.patch("settings", json=dict(version=1, queue_limit=1)).status_code == 200
    a = c.post("runs", json=payload).json()
    assert c.post("runs", json=payload).status_code == 429
    assert c.patch("models/light", json=dict(version=1, model="new")).status_code == 200
    c.get(a["events_url"].split("v1/")[1])
    path = "runs/" + a["run_id"]
    old = c.get(path).json()
    assert old["snapshot"]["config"]["models"]["light"]["model"] == "light"
    retry = c.post(path + "/retry").json()
    assert retry["run_id"] != a["run_id"]
    c.get(retry["events_url"].split("v1/")[1])
    assert c.get("runs/" + retry["run_id"]).json()["parent"] == a["run_id"]
