from app.config import get_settings
from app.routers import tasks


def test_task_url_needs_the_secret(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "cron_secret", "s3cret-value")
    calls = []
    monkeypatch.setattr(tasks, "_run_scheduler", lambda: calls.append(1))
    assert client.get("/api/tasks/send-notifications?key=wrong").status_code == 404
    assert client.get("/api/tasks/send-notifications").status_code == 422
    assert client.get("/api/tasks/send-notifications?key=s3cret-value").status_code == 200
    assert client.head("/api/tasks/send-notifications?key=s3cret-value").status_code == 200
    assert calls == [1, 1]


def test_task_url_is_off_without_a_secret(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "cron_secret", "")
    assert client.get("/api/tasks/send-notifications?key=").status_code == 404


def test_task_url_leaves_the_database_alone_until_a_reminder_is_due(client, monkeypatch):
    from datetime import timedelta

    from app import scheduler
    from app.notifications import utcnow

    monkeypatch.setattr(get_settings(), "cron_secret", "s3cret-value")
    runs = []

    def fake_run_once(db):
        runs.append(1)
        return {"checked": 0, "sent": 0, "skipped": 0, "next_check": utcnow() + timedelta(hours=1)}

    monkeypatch.setattr(scheduler, "run_once", fake_run_once)
    tasks.wake()
    url = "/api/tasks/send-notifications?key=s3cret-value"
    assert client.get(url).json() == {"ok": True}
    assert runs == [1]
    # Nothing is due for an hour: the next visits don't touch the database.
    assert client.get(url).json()["skipped"]
    assert client.get(url).json()["skipped"]
    assert runs == [1]
    # Using the app (here: asking who is signed in) makes the next visit check again.
    client.get("/api/auth/me")
    assert client.get(url).json() == {"ok": True}
    assert runs == [1, 1]
    tasks.wake()


def test_database_outage_is_reported_clearly(client):
    from sqlalchemy.exc import OperationalError

    from app.db import get_db
    from app.main import app

    def paused_database():
        raise OperationalError("SELECT 1", {}, Exception("project is paused"))
        yield  # pragma: no cover

    app.dependency_overrides[get_db] = paused_database
    res = client.post("/api/auth/login", json={"email": "a@example.com", "password": "whatever-123"})
    assert res.status_code == 503
    assert "database" in res.json()["detail"]


def test_server_starts_while_the_database_is_down_and_recovers(session_factory, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.exc import OperationalError

    from app import main

    down = {"now": True}
    real_init_db = main.init_db

    def init_db():
        if down["now"]:
            raise OperationalError("SELECT 1", {}, Exception("project is paused"))
        real_init_db()

    monkeypatch.setattr(main, "init_db", init_db)
    monkeypatch.setattr(main, "_db_ready", False)
    with TestClient(main.app) as c:  # start-up does not crash
        assert c.get("/api/health").status_code == 200
        res = c.get("/api/auth/me")
        assert res.status_code == 503 and "database" in res.json()["detail"]
        down["now"] = False  # the database is back (e.g. a new month on Neon's free plan)
        assert c.get("/api/auth/me").status_code == 401
        assert main._db_ready
