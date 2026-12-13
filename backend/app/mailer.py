"""Sending email.

1. **Brevo's HTTPS API** when BREVO_API_KEY is set. Use this in production: many hosts,
   including Render's free plan, block outgoing SMTP, but HTTPS always works.
2. **SMTP** (e.g. Gmail with an App Password) when SMTP_* is set - fine on your own computer.
3. Otherwise the email is **printed** to the terminal, so you can still click links while testing.

Failures raise an exception; callers decide whether to show it or just log it.
"""

import logging
import smtplib
import ssl
from email.message import EmailMessage

import httpx

from .config import get_settings

log = logging.getLogger("wordpop.mail")
BREVO_URL = "https://api.brevo.com/v3/smtp/email"


class EmailError(Exception):
    pass


def _send_brevo(to: str, subject: str, text: str, html: str | None) -> None:
    s = get_settings()
    if not s.mail_from:
        raise EmailError("MAIL_FROM is not set (it must be a sender verified in Brevo)")
    body = {
        "sender": {"name": "WordPop", "email": s.mail_from},
        "to": [{"email": to}],
        "subject": subject,
        "textContent": text,
    }
    if html:
        body["htmlContent"] = html
    try:
        r = httpx.post(
            BREVO_URL, json=body, timeout=15,
            headers={"api-key": s.brevo_api_key, "accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise EmailError(f"Brevo couldn't be reached: {exc}") from exc
    if r.status_code >= 300:
        # Brevo's message says what's wrong (e.g. sender not verified); it never contains the key.
        raise EmailError(f"Brevo answered {r.status_code}: {r.text[:300]}")


def send_email(to: str, subject: str, text: str, html: str | None = None) -> None:
    s = get_settings()
    if s.brevo_api_key:
        _send_brevo(to, subject, text, html)
        log.info("Sent '%s' email to user (Brevo)", subject)
        return
    if not (s.smtp_host and s.smtp_user and s.smtp_password):
        line = "-" * 52
        print(f"\n{line}\nEMAIL (SMTP not configured, printing instead)\nTo: {to}\n"
              f"Subject: {subject}\n\n{text}\n{line}\n", flush=True)
        return

    msg = EmailMessage()
    msg["From"] = f"WordPop <{s.mail_from}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")

    context = ssl.create_default_context()
    if s.smtp_port == 465:
        with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=context, timeout=15) as server:
            server.login(s.smtp_user, s.smtp_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as server:
            server.starttls(context=context)
            server.login(s.smtp_user, s.smtp_password)
            server.send_message(msg)
    log.info("Sent '%s' email to user", subject)


def password_reset_email(link: str, minutes: int) -> tuple[str, str, str]:
    subject = "Reset your WordPop password"
    text = (
        "Hi,\n\nSomeone (hopefully you) asked to reset your WordPop password.\n\n"
        f"Open this link to choose a new password:\n{link}\n\n"
        f"The link works once and expires in {minutes} minutes.\n"
        "If you didn't ask for this, you can ignore this email - your password won't change.\n\n"
        "- WordPop"
    )
    html = f"""\
<div style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:480px;margin:auto;color:#111827">
  <h2 style="color:#4F46E5">Reset your WordPop password</h2>
  <p>Someone (hopefully you) asked to reset your WordPop password.</p>
  <p><a href="{link}" style="display:inline-block;background:#4F46E5;color:#fff;padding:12px 20px;
     border-radius:10px;text-decoration:none;font-weight:600">Choose a new password</a></p>
  <p style="color:#6B7280;font-size:14px">The link works once and expires in {minutes} minutes.
     If you didn't ask for this, you can ignore this email.</p>
</div>"""
    return subject, text, html


def plus_code_email(code: str, length: str, link: str, note: str = "") -> tuple[str, str, str]:
    """The email that gives someone a WordPop Plus code. `note` is a personal line from the owner."""
    from html import escape

    subject = "Your free WordPop Plus code 🎟"
    note_text = f"{note.strip()}\n\n" if note.strip() else ""
    text = (
        f"Hi,\n\n{note_text}Here's a free WordPop Plus code for you: {code}\n"
        f"It gives you the natural voices (Canadian and American) {length}.\n\n"
        f"Use it here: {link}\n"
        "Or open WordPop, sign in, and go to Settings -> Voice -> I have a code\n\n"
        "No card is needed.\n\n- WordPop"
    )
    note_html = (
        f'<p style="background:#FFF7E0;border-radius:10px;padding:10px 14px">{escape(note.strip())}</p>'
        if note.strip() else ""
    )
    html = f"""\
<div style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:480px;margin:auto;color:#111827">
  <h2 style="color:#6E3E00">A free WordPop Plus code for you 🎟</h2>
  {note_html}
  <p>Your code gives you WordPop's natural voices (Canadian and American) <b>{escape(length)}</b>:</p>
  <p style="font-size:24px;font-weight:700;letter-spacing:2px;background:#FFC929;color:#3B2300;
     display:inline-block;padding:10px 18px;border-radius:12px">{escape(code)}</p>
  <p><a href="{escape(link)}" style="display:inline-block;background:#6E3E00;color:#FFF7E0;padding:12px 20px;
     border-radius:10px;text-decoration:none;font-weight:600">Use my code</a></p>
  <p style="color:#6B7280;font-size:14px">Or open WordPop, sign in, and go to
     <b>Settings → Voice → I have a code</b> No card is needed.</p>
</div>"""
    return subject, text, html
