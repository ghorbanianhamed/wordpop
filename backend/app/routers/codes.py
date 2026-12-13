"""WordPop Plus codes: the owner creates them (admin only); anyone can redeem one to get Plus
free for a while or forever - no card needed.
"""

import logging
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import billing
from ..config import get_settings
from ..db import get_db
from ..mailer import plus_code_email, send_email
from ..models import PlusCode, PlusCodeRedemption, User
from ..security import get_current_user, require_admin
from ..srs import as_utc

router = APIRouter(prefix="/api", tags=["WordPop Plus codes"])
log = logging.getLogger("wordpop.codes")

CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{2,38}[A-Z0-9]$")
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I/L, easy to read aloud
MAX_FAILED_TRIES = 10  # per person per hour, so codes can't be guessed
_failed: dict[int, deque] = defaultdict(deque)


def normalize(code: str) -> str:
    return re.sub(r"\s+", "", code).upper()


def new_code() -> str:
    part = lambda: "".join(secrets.choice(ALPHABET) for _ in range(4))  # noqa: E731
    return f"WP-{part()}-{part()}"


def _too_many_failures(user_id: int) -> bool:
    tries, hour_ago = _failed[user_id], time.monotonic() - 3600
    while tries and tries[0] < hour_ago:
        tries.popleft()
    return len(tries) >= MAX_FAILED_TRIES


def _fail(user_id: int, code: int, message: str):
    _failed[user_id].append(time.monotonic())
    raise HTTPException(code, message)


def _out(c: PlusCode) -> dict:
    return {
        "id": c.id, "code": c.code, "days": c.days, "max_uses": c.max_uses, "uses": c.uses,
        "expires_at": as_utc(c.expires_at).isoformat() if c.expires_at else None,
        "active": c.active, "note": c.note, "created_at": as_utc(c.created_at).isoformat(),
    }


# ---------- redeem (everyone) ----------

class RedeemIn(BaseModel):
    code: str = Field(min_length=1, max_length=60)


@router.post("/plus/redeem")
def redeem(data: RedeemIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if _too_many_failures(user.id):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many tries – please wait an hour and try again"
        )
    now = datetime.now(UTC)
    code = db.scalar(select(PlusCode).where(PlusCode.code == normalize(data.code)))
    if code is None or not code.active:
        _fail(user.id, status.HTTP_404_NOT_FOUND, "That code isn't valid – check it and try again")
    if code.expires_at and as_utc(code.expires_at) < now:
        _fail(user.id, status.HTTP_410_GONE, "That code has expired")
    if db.scalar(select(PlusCodeRedemption).where(
        PlusCodeRedemption.code_id == code.id, PlusCodeRedemption.user_id == user.id
    )):
        raise HTTPException(status.HTTP_409_CONFLICT, "You've already used this code")

    # Count the use only if there is one left (safe even if two people redeem at the same moment).
    taken = db.execute(
        update(PlusCode).where(PlusCode.id == code.id, PlusCode.uses < PlusCode.max_uses)
        .values(uses=PlusCode.uses + 1)
    ).rowcount
    if not taken:
        db.rollback()
        _fail(user.id, status.HTTP_410_GONE, "That code has already been used up")
    try:
        db.add(PlusCodeRedemption(code_id=code.id, user_id=user.id, redeemed_at=now))
        start = max(now, as_utc(user.plus_code_until) or now)
        user.plus_code_until = billing.FOREVER if code.days is None else min(
            billing.FOREVER, start + timedelta(days=code.days)
        )
        db.commit()
    except IntegrityError as exc:  # the same person redeeming twice at once
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "You've already used this code") from exc
    return billing.status(user)


# ---------- create and manage (admin) ----------

class CodeIn(BaseModel):
    code: str = Field(default="", max_length=40)  # empty: make one up
    days: int | None = Field(default=30, ge=1, le=3650)  # None: forever
    max_uses: int = Field(default=1, ge=1, le=100_000)
    expires_on: date | None = None  # last day the code can be redeemed
    note: str = Field(default="", max_length=200)


class CodeUpdate(BaseModel):
    active: bool | None = None
    note: str | None = Field(default=None, max_length=200)


@router.get("/admin/codes")
def list_codes(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    return [_out(c) for c in db.scalars(select(PlusCode).order_by(PlusCode.created_at.desc()))]


@router.post("/admin/codes", status_code=status.HTTP_201_CREATED)
def create_code(data: CodeIn, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    code = normalize(data.code) or new_code()
    if not CODE_RE.match(code):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Use 4–40 letters, numbers or dashes, e.g. TESTERS2027"
        )
    if db.scalar(select(PlusCode).where(PlusCode.code == code)):
        raise HTTPException(status.HTTP_409_CONFLICT, "That code already exists")
    expires = datetime.combine(data.expires_on, dtime.max, tzinfo=UTC) if data.expires_on else None
    c = PlusCode(
        code=code, days=data.days, max_uses=data.max_uses, expires_at=expires, note=data.note.strip()
    )
    db.add(c)
    db.commit()
    return _out(c)


@router.patch("/admin/codes/{code_id}")
def update_code(
    code_id: int, data: CodeUpdate, _: User = Depends(require_admin), db: Session = Depends(get_db)
):
    c = db.get(PlusCode, code_id)
    if not c:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Code not found")
    if data.active is not None:
        c.active = data.active
    if data.note is not None:
        c.note = data.note.strip()
    db.commit()
    return _out(c)


# ---------- email a code (admin) ----------

def describe_length(days: int | None) -> str:
    if days is None:
        return "with no end date"
    if days % 365 == 0:
        n = days // 365
        return f"for {n} year{'s' if n > 1 else ''}"
    if days % 30 == 0:
        n = days // 30
        return f"for {n} month{'s' if n > 1 else ''}"
    return f"for {days} days"


def _send_code(c: PlusCode, email: str, note: str) -> None:
    link = f"{get_settings().app_url}/?redeem={c.code}"
    subject, text, html = plus_code_email(c.code, describe_length(c.days), link, note)
    try:
        send_email(email, subject, text, html)
    except Exception as exc:  # email service down, wrong key, SMTP blocked by the host...
        log.warning("Could not send a WordPop Plus code email: %r", exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Couldn't send the email – check the email settings"
        ) from exc


class SendIn(BaseModel):
    email: EmailStr
    note: str = Field(default="", max_length=500)  # a personal line in the email


class GiveIn(SendIn):
    days: int | None = Field(default=365, ge=1, le=3650)  # None: forever


@router.post("/admin/codes/{code_id}/send")
def send_code(code_id: int, data: SendIn, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Email an existing code (e.g. a group code) to someone."""
    c = db.get(PlusCode, code_id)
    if not c:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Code not found")
    if not c.active or c.uses >= c.max_uses or (c.expires_at and as_utc(c.expires_at) < datetime.now(UTC)):
        raise HTTPException(status.HTTP_409_CONFLICT, "This code can't be used any more")
    _send_code(c, data.email, data.note)
    return {"sent": True, "to": data.email}


@router.post("/admin/codes/give", status_code=status.HTTP_201_CREATED)
def give_code(data: GiveIn, _: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Make a new personal (single-use) code and email it in one step."""
    code = new_code()
    while db.scalar(select(PlusCode).where(PlusCode.code == code)):
        code = new_code()
    c = PlusCode(code=code, days=data.days, max_uses=1, note=f"emailed to {data.email}"[:200])
    db.add(c)
    db.flush()
    _send_code(c, data.email, data.note)  # if sending fails, the code isn't kept
    db.commit()
    return {**_out(c), "sent": True, "to": data.email}
