from datetime import UTC, datetime, timedelta

import pytest

from app import billing
from app.config import get_settings
from app.models import PlusCode, User
from app.routers import codes as codes_router


@pytest.fixture(autouse=True)
def _plus_on(monkeypatch):
    """Payments set up (so Plus is something you can get), fresh guess counter per test."""
    s = get_settings()
    for key, value in {"stripe_secret_key": "sk_test_x", "stripe_price_monthly": "price_m",
                       "stripe_price_yearly": "price_y"}.items():
        monkeypatch.setattr(s, key, value)
    codes_router._failed.clear()


def admin_session(client):
    client.post("/api/auth/signup", json={"email": "admin@example.com", "password": "password1"})


def make_code(client, **kw):
    r = client.post("/api/admin/codes", json=kw)
    assert r.status_code == 201, r.text
    return r.json()


def as_user(client, email="friend@example.com"):
    client.post("/api/auth/logout")
    client.post("/api/auth/signup", json={"email": email, "password": "password1"})


def test_only_admins_manage_codes(user_client):
    assert user_client.get("/api/admin/codes").status_code == 403
    assert user_client.post("/api/admin/codes", json={}).status_code == 403


def test_redeem_a_code_for_a_month(client):
    admin_session(client)
    code = make_code(client, days=30, note="for Sara")
    assert code["code"].startswith("WP-") and code["max_uses"] == 1
    as_user(client)
    assert client.get("/api/billing/status").json()["plus"] is False

    r = client.post("/api/plus/redeem", json={"code": " " + code["code"].lower() + " "})  # any case, spaces ok
    assert r.status_code == 200 and r.json()["reason"] == "code" and r.json()["plus"] is True
    until = datetime.fromisoformat(r.json()["code_until"])
    assert timedelta(days=29) < until - datetime.now(UTC) <= timedelta(days=30)
    assert client.post("/api/plus/redeem", json={"code": code["code"]}).status_code == 409  # once per person

    as_user(client, "someone@example.com")  # single-use: nobody else can use it now
    assert client.post("/api/plus/redeem", json={"code": code["code"]}).status_code == 410


def test_group_code_forever_and_natural_voices_unlock(client, monkeypatch):
    admin_session(client)
    code = make_code(client, code="testers2027", days=None, max_uses=2)
    assert code["code"] == "TESTERS2027"
    monkeypatch.setattr(get_settings(), "azure_speech_key", "k")
    monkeypatch.setattr(get_settings(), "azure_speech_region", "canadacentral")
    from app import tts
    monkeypatch.setattr(tts, "_synthesize", lambda voice, text: b"mp3")
    for email in ("a@example.com", "b@example.com"):
        as_user(client, email)
        st = client.post("/api/plus/redeem", json={"code": "TESTERS2027"}).json()
        assert st["code_forever"] is True and st["plus"] is True
        # even with the free trial long over, the natural voices work
        assert client.get("/api/tts", params={"text": "Obviously"}).status_code == 200
    as_user(client, "c@example.com")
    assert client.post("/api/plus/redeem", json={"code": "TESTERS2027"}).status_code == 410


def test_second_code_adds_time(client, session_factory):
    admin_session(client)
    a, b = make_code(client, days=30), make_code(client, days=90)
    as_user(client)
    client.post("/api/plus/redeem", json={"code": a["code"]})
    until = datetime.fromisoformat(client.post("/api/plus/redeem", json={"code": b["code"]}).json()["code_until"])
    assert timedelta(days=119) < until - datetime.now(UTC) <= timedelta(days=120)


def test_expired_disabled_and_unknown_codes(client):
    admin_session(client)
    old = make_code(client, code="OLDCODE", expires_on="2020-01-01")
    off = make_code(client, code="OFFCODE")
    assert client.patch(f"/api/admin/codes/{off['id']}", json={"active": False}).json()["active"] is False
    assert client.post("/api/admin/codes", json={"code": "!!"}).status_code == 422
    assert client.post("/api/admin/codes", json={"code": "oldcode"}).status_code == 409
    as_user(client)
    assert client.post("/api/plus/redeem", json={"code": old["code"]}).status_code == 410
    assert client.post("/api/plus/redeem", json={"code": "OFFCODE"}).status_code == 404
    assert client.post("/api/plus/redeem", json={"code": "NOPE-1234"}).status_code == 404


def test_guessing_is_limited(client):
    admin_session(client)
    real = make_code(client)
    as_user(client)
    for i in range(codes_router.MAX_FAILED_TRIES):
        assert client.post("/api/plus/redeem", json={"code": f"GUESS{i:04d}"}).status_code == 404
    assert client.post("/api/plus/redeem", json={"code": real["code"]}).status_code == 429


def test_code_plus_ends_when_time_is_up(client, session_factory):
    admin_session(client)
    code = make_code(client, days=30)
    as_user(client)
    client.post("/api/plus/redeem", json={"code": code["code"]})
    with session_factory() as db:
        u = db.query(User).filter_by(email="friend@example.com").one()
        u.plus_code_until = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()
    assert client.get("/api/billing/status").json()["reason"] is None


def test_admin_list_shows_uses(client, session_factory):
    admin_session(client)
    make_code(client, code="TEAM2027", max_uses=5, note="team")
    as_user(client)
    client.post("/api/plus/redeem", json={"code": "TEAM2027"})
    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"email": "admin@example.com", "password": "password1"})
    listed = client.get("/api/admin/codes").json()
    assert listed[0]["code"] == "TEAM2027" and listed[0]["uses"] == 1 and listed[0]["note"] == "team"
    with session_factory() as db:
        assert db.query(PlusCode).count() == 1
    assert billing.FOREVER.year == 2100
