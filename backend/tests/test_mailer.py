import pytest

from app import mailer
from app.config import get_settings


class Resp:
    def __init__(self, status, text=""):
        self.status_code, self.text = status, text


@pytest.fixture()
def brevo(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "brevo_api_key", "xkeysib-test")
    monkeypatch.setattr(s, "mail_from", "wordpop.app.help@gmail.com")
    calls = []

    def fake_post(url, **kw):
        calls.append((url, kw))
        return Resp(201, '{"messageId":"<1@brevo>"}')

    monkeypatch.setattr(mailer.httpx, "post", fake_post)
    return calls


def test_brevo_is_used_when_configured(brevo):
    mailer.send_email("sara@example.com", "Hi", "plain text", "<p>html</p>")
    url, kw = brevo[0]
    assert url == "https://api.brevo.com/v3/smtp/email"
    assert kw["headers"]["api-key"] == "xkeysib-test"
    assert kw["json"] == {
        "sender": {"name": "WordPop", "email": "wordpop.app.help@gmail.com"},
        "to": [{"email": "sara@example.com"}], "subject": "Hi",
        "textContent": "plain text", "htmlContent": "<p>html</p>",
    }


def test_brevo_errors_are_explained(brevo, monkeypatch):
    monkeypatch.setattr(mailer.httpx, "post", lambda url, **kw: Resp(400, '{"message":"sender not valid"}'))
    with pytest.raises(mailer.EmailError, match="400.*sender not valid"):
        mailer.send_email("sara@example.com", "Hi", "text")


def test_brevo_needs_a_sender(brevo, monkeypatch):
    monkeypatch.setattr(get_settings(), "mail_from", "")
    with pytest.raises(mailer.EmailError, match="MAIL_FROM"):
        mailer.send_email("sara@example.com", "Hi", "text")


def test_without_any_email_setup_it_prints(monkeypatch, capsys):
    s = get_settings()
    monkeypatch.setattr(s, "brevo_api_key", "")
    monkeypatch.setattr(s, "smtp_host", "")
    mailer.send_email("sara@example.com", "Hi", "the text")
    assert "To: sara@example.com" in capsys.readouterr().out
