from app.config import get_settings
from app.models import Word, WordImage

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200


def _word(client, text="Obviously"):
    return client.post("/api/words", json={"text": text, "meaning": "clearly"}).json()["id"]


def put(client, wid, data, mime="image/jpeg"):
    return client.put(f"/api/words/{wid}/image", content=data, headers={"content-type": mime})


def test_add_view_replace_and_remove_a_picture(user_client):
    wid = _word(user_client)
    assert user_client.get("/api/words").json()[0]["image_updated_at"] is None

    r = put(user_client, wid, JPEG)
    assert r.status_code == 200 and r.json()["size"] == len(JPEG)
    listed = user_client.get("/api/words").json()[0]
    assert listed["image_updated_at"]

    img = user_client.get(f"/api/words/{wid}/image")
    assert img.status_code == 200 and img.content == JPEG
    assert img.headers["content-type"] == "image/jpeg" and img.headers["x-content-type-options"] == "nosniff"

    assert put(user_client, wid, PNG, "image/png").status_code == 200  # replace
    assert user_client.get(f"/api/words/{wid}/image").headers["content-type"] == "image/png"

    assert user_client.delete(f"/api/words/{wid}/image").status_code == 204
    assert user_client.get(f"/api/words/{wid}/image").status_code == 404
    assert user_client.get("/api/words").json()[0]["image_updated_at"] is None


def test_only_real_pictures_within_the_size_limit(user_client, monkeypatch):
    wid = _word(user_client)
    assert put(user_client, wid, b"<svg onload=alert(1)>", "image/jpeg").status_code == 415  # not really a JPEG
    assert put(user_client, wid, b"", "image/jpeg").status_code == 415
    monkeypatch.setattr(get_settings(), "image_max_bytes", 100)
    assert put(user_client, wid, JPEG).status_code == 413


def test_pictures_are_private(client):
    client.post("/api/auth/signup", json={"email": "owner@example.com", "password": "password1"})
    wid = _word(client)
    put(client, wid, JPEG)
    client.post("/api/auth/logout")
    client.post("/api/auth/signup", json={"email": "other@example.com", "password": "password1"})
    assert client.get(f"/api/words/{wid}/image").status_code == 404
    assert put(client, wid, PNG, "image/png").status_code == 404
    assert client.delete(f"/api/words/{wid}/image").status_code == 404


def test_picture_limit_per_user(user_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "images_per_user", 1)
    first, second = _word(user_client, "one"), _word(user_client, "two")
    assert put(user_client, first, JPEG).status_code == 200
    assert put(user_client, first, PNG, "image/png").status_code == 200  # replacing is fine
    assert put(user_client, second, JPEG).status_code == 409


def test_deleting_entries_or_the_account_removes_pictures(user_client, session_factory):
    a, b = _word(user_client, "one"), _word(user_client, "two")
    put(user_client, a, JPEG), put(user_client, b, JPEG)
    assert user_client.delete(f"/api/words/{a}").status_code == 204
    with session_factory() as db:
        assert db.query(WordImage).count() == 1
    assert user_client.post("/api/words/delete-many", json={"ids": [b]}).json() == {"deleted": 1}
    with session_factory() as db:
        assert db.query(WordImage).count() == 0
    c = _word(user_client, "three")
    put(user_client, c, JPEG)
    assert user_client.delete("/api/auth/me").status_code == 204
    with session_factory() as db:
        assert db.query(WordImage).count() == 0 and db.query(Word).count() == 0
