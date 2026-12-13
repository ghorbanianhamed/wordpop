"""AI fill: meaning, examples and a usage note for an entry, with daily limits per person."""

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import ai, billing
from ..config import get_settings
from ..db import get_db
from ..models import AiUsage, User
from ..security import get_current_user

log = logging.getLogger("wordpop.ai")
router = APIRouter(prefix="/api/ai", tags=["AI fill"])

PLUS_REASONS = {"admin", "subscription", "code", "trial"}


class FillIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    language: str | None = Field(default=None, min_length=2, max_length=40, pattern=r"^[A-Za-z ()-]+$")


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def daily_limit(user: User) -> int:
    s = get_settings()
    return s.ai_daily_limit_plus if billing.plus_reason(user) in PLUS_REASONS else s.ai_daily_limit_free


def used_today(db: Session, user: User) -> int:
    row = db.scalar(select(AiUsage).where(AiUsage.user_id == user.id, AiUsage.day == _today()))
    return row.count if row else 0


def _status(db: Session, user: User) -> dict:
    limit, used = daily_limit(user), used_today(db, user)
    return {
        "enabled": ai.enabled(),
        "limit": limit,
        "used": used,
        "remaining": max(0, limit - used),
        "plus_limit": get_settings().ai_daily_limit_plus,
        "language": user.ai_language,
    }


@router.get("/status")
def get_status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _status(db, user)


@router.post("/fill")
def fill(data: FillIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not ai.enabled():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "AI fill isn't set up yet")
    if used_today(db, user) >= daily_limit(user):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "You've used today's AI fills – more tomorrow"
        )
    app_today = db.scalar(select(func.coalesce(func.sum(AiUsage.count), 0)).where(AiUsage.day == _today()))
    if app_today >= get_settings().ai_app_daily_limit:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "AI is busy today – please try again tomorrow")

    language = data.language or user.ai_language or "English"
    try:
        result = ai._fill(data.text.strip(), language)
    except ai.AiBusy as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "AI is busy right now – try again in a minute"
        ) from exc
    except ai.AiError as exc:
        log.warning("AI fill failed: %r", exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "AI couldn't help with this one – try again"
        ) from exc

    # Count only fills that worked.
    row = db.scalar(select(AiUsage).where(AiUsage.user_id == user.id, AiUsage.day == _today()))
    if row is None:
        row = AiUsage(user_id=user.id, day=_today(), count=0)
        db.add(row)
    row.count += 1
    db.commit()
    return {**result, "language": language, **_status(db, user)}
