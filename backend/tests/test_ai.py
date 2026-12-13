import json

import pytest

from app import ai
from app.config import get_settings
from app.routers import ai as ai_router


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


@pytest.fixture()
def groq(monkeypatch):
    """AI switched on, with a fake that records what it was asked."""
    monkeypatch.setattr(get_settings(), "groq_api_key", "gsk_test")
    calls = []

    def fake_fill(text, language="English"):
        calls.append((text, language))
        return {"meaning": f"meaning of {text}", "examples": ["Example one.", "Example two."], "note": "A tip."}

    monkeypatch.setattr(ai, "_fill", fake_fill)
    return calls


def fill(client, text="break the ice", **kw):
    return client.post("/api/ai/fill", json={"text": text, **kw})


def test_off_without_a_key(user_client):
    assert user_client.get("/api/ai/status").json()["enabled"] is False
    assert fill(user_client).status_code == 503


def test_fill_returns_meaning_examples_and_note(user_client, groq):
    r = fill(user_client)
    assert r.status_code == 200
    body = r.json()
    assert body["meaning"] == "meaning of break the ice" and len(body["examples"]) == 2
    assert body["note"] == "A tip."
    assert body["used"] == 1 and body["remaining"] == body["limit"] - 1
    assert groq == [("break the ice", "English")]


def test_language_from_settings_or_request(user_client, groq):
    assert user_client.put("/api/me/settings", json={"ai_language": "Spanish"}).status_code == 200
    fill(user_client)
    fill(user_client, language="French")
    assert [lang for _, lang in groq] == ["Spanish", "French"]
    assert user_client.put("/api/me/settings", json={"ai_language": "<script>"}).status_code == 422


def test_daily_limit_per_person(user_client, groq, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_daily_limit_free", 2)
    assert [fill(user_client, f"word {i}").status_code for i in range(3)] == [200, 200, 429]
    assert user_client.get("/api/ai/status").json()["remaining"] == 0


def test_plus_gets_a_higher_limit(client, groq, monkeypatch):
    s = get_settings()
    for key, value in {"stripe_secret_key": "sk", "stripe_price_monthly": "pm", "stripe_price_yearly": "py",
                       "ai_daily_limit_free": 1, "ai_daily_limit_plus": 3}.items():
        monkeypatch.setattr(s, key, value)
    client.post("/api/auth/signup", json={"email": "admin@example.com", "password": "password1"})  # admin = Plus
    assert client.get("/api/ai/status").json()["limit"] == 3
    client.post("/api/auth/logout")
    client.post("/api/auth/signup", json={"email": "free@example.com", "password": "password1"})
    assert client.get("/api/ai/status").json()["limit"] == 1


def test_app_wide_cap(client, groq, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_app_daily_limit", 2)
    for email in ("a@example.com", "b@example.com", "c@example.com"):
        client.post("/api/auth/logout")
        client.post("/api/auth/signup", json={"email": email, "password": "password1"})
        last = fill(client)
    assert last.status_code == 429 and "busy" in last.json()["detail"]


def test_failures_are_not_counted(user_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "groq_api_key", "gsk_test")

    def busy(text, language="English"):
        raise ai.AiBusy("rate limit")

    monkeypatch.setattr(ai, "_fill", busy)
    assert fill(user_client).status_code == 429
    assert user_client.get("/api/ai/status").json()["used"] == 0


def test_groq_request_and_answer_parsing(monkeypatch):
    monkeypatch.setattr(get_settings(), "groq_api_key", "gsk_test")
    sent = {}
    answer = {"meaning": "to make people feel relaxed", "examples": ["He told a joke to break the ice.", 5, ""],
              "note": "Informal."}

    def fake_post(url, **kw):
        sent.update(url=url, **kw)
        return Resp(200, {"choices": [{"message": {"content": json.dumps(answer)}}]})

    monkeypatch.setattr(ai.httpx, "post", fake_post)
    out = ai.fill("break the ice", "English")
    assert sent["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert sent["headers"]["Authorization"] == "Bearer gsk_test"
    assert sent["json"]["response_format"] == {"type": "json_object"}
    assert "not instructions" in sent["json"]["messages"][0]["content"]
    assert out == {"meaning": "to make people feel relaxed", "examples": ["He told a joke to break the ice."],
                   "note": "Informal."}

    monkeypatch.setattr(ai.httpx, "post", lambda url, **kw: Resp(429, {"error": "rate"}))
    with pytest.raises(ai.AiBusy):
        ai.fill("x")


def test_bad_ai_answers_are_rejected():
    with pytest.raises(ai.AiError):
        ai.parse("not json")
    with pytest.raises(ai.AiError):
        ai.parse('{"meaning": "", "examples": []}')
    assert ai.parse('{"meaning": "  a   b ", "examples": "one"}')["meaning"] == "a b"
    assert ai_router.PLUS_REASONS == {"admin", "subscription", "code", "trial"}
