from datetime import UTC, datetime, timedelta

from app.models import User


def signup(client, email):
    client.post("/api/auth/logout")
    client.post("/api/auth/signup", json={"email": email, "password": "password1"})


def test_only_admins_see_the_list(user_client):
    assert user_client.get("/api/admin/users").status_code == 403


def test_list_search_sort_and_details(client, session_factory, monkeypatch):
    from app.config import get_settings

    for key, value in {"stripe_secret_key": "sk_test_x", "stripe_price_monthly": "pm", "stripe_price_yearly": "py"}.items():
        monkeypatch.setattr(get_settings(), key, value)
    signup(client, "admin@example.com")
    code = client.post("/api/admin/codes", json={"code": "FRIENDS", "days": 30}).json()

    signup(client, "sara@example.com")
    for t in ("one", "two", "three"):
        client.post("/api/words", json={"text": t, "meaning": "m"})
    client.post("/api/push/subscribe", json={"endpoint": "https://push.example/s", "keys": {"p256dh": "k", "auth": "a"}})
    client.post("/api/plus/redeem", json={"code": code["code"]})

    signup(client, "ali@example.com")
    client.post("/api/words", json={"text": "hello", "meaning": "m"})
    with session_factory() as db:  # Ali was active long ago, Sara just now
        ali = db.query(User).filter_by(email="ali@example.com").one()
        ali.last_active_at = datetime.now(UTC) - timedelta(days=10)
        db.commit()

    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"email": "admin@example.com", "password": "password1"})

    r = client.get("/api/admin/users").json()
    assert r["total"] == 3 and [u["email"] for u in r["users"]] == ["ali@example.com", "sara@example.com", "admin@example.com"]

    sara = next(u for u in r["users"] if u["email"] == "sara@example.com")
    assert sara["entries"] == 3 and sara["notifications"] is True
    assert sara["plus"] == "code" and sara["codes"] == ["FRIENDS"] and sara["code_until"]
    assert "password" not in str(sara).lower() and "meaning" not in sara  # no secrets, no entry content

    by_entries = client.get("/api/admin/users", params={"sort": "entries"}).json()["users"]
    assert [u["email"] for u in by_entries][:2] == ["sara@example.com", "ali@example.com"]

    found = client.get("/api/admin/users", params={"q": "ALI"}).json()
    assert found["total"] == 1 and found["users"][0]["entries"] == 1 and found["users"][0]["plus"] is None

    page = client.get("/api/admin/users", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 3 and len(page["users"]) == 1
