"""For the app owner: analytics (sign-ups, activity, retention) and the list of accounts.

Only emails listed in ADMIN_EMAILS can call these endpoints. The account list shows email,
dates, counts and WordPop Plus status - never the content of anyone's entries.
"""

from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, nulls_last, select
from sqlalchemy.orm import Session

from .. import billing
from ..db import get_db
from ..models import PlusCode, PlusCodeRedemption, PushSubscription, ReviewEvent, User, Word
from ..security import require_admin
from ..srs import as_utc

router = APIRouter(prefix="/api/admin", tags=["admin"])


def retention(users: list[User], days: int, now: datetime) -> int | None:
    """% of users (who signed up at least `days` ago) that were active `days`+ after signing up."""
    eligible = [u for u in users if now - as_utc(u.created_at) >= timedelta(days=days)]
    if not eligible:
        return None
    kept = [
        u
        for u in eligible
        if u.last_active_at and as_utc(u.last_active_at) - as_utc(u.created_at) >= timedelta(days=days)
    ]
    return round(100 * len(kept) / len(eligible))


@router.get("/stats")
def stats(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    now = datetime.now(UTC)
    users = list(db.scalars(select(User)))
    week_ago = now - timedelta(days=7)
    word_counts = dict(db.execute(select(Word.user_id, func.count()).group_by(Word.user_id)).all())
    with_push = db.scalar(select(func.count(func.distinct(PushSubscription.user_id))))

    return {
        "users_total": len(users),
        "signups_last_7_days": sum(1 for u in users if as_utc(u.created_at) >= week_ago),
        "active_last_7_days": sum(
            1 for u in users if u.last_active_at and as_utc(u.last_active_at) >= week_ago
        ),
        "users_with_notifications": with_push or 0,
        "users_with_10_plus_words": sum(1 for c in word_counts.values() if c >= 10),
        "avg_words_per_user": round(sum(word_counts.values()) / len(users), 1) if users else 0,
        "reviews_last_7_days": db.scalar(
            select(func.count()).select_from(ReviewEvent).where(ReviewEvent.created_at >= week_ago)
        ),
        "retention_day_1_pct": retention(users, 1, now),
        "retention_day_7_pct": retention(users, 7, now),
        "retention_day_28_pct": retention(users, 28, now),
    }


def _iso(dt: datetime | None) -> str | None:
    return as_utc(dt).isoformat() if dt else None


@router.get("/users")
def list_users(
    q: str = "",
    sort: Literal["newest", "active", "entries"] = "newest",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Accounts with email, dates, counts, notifications and WordPop Plus status."""
    entries = (
        select(Word.user_id, func.count().label("n")).group_by(Word.user_id).subquery()
    )
    stmt = select(User, func.coalesce(entries.c.n, 0)).outerjoin(entries, entries.c.user_id == User.id)
    if q.strip():
        stmt = stmt.where(func.lower(User.email).contains(q.strip().lower()))
    order = {
        "newest": [User.created_at.desc()],
        "active": [nulls_last(User.last_active_at.desc()), User.created_at.desc()],
        "entries": [func.coalesce(entries.c.n, 0).desc(), User.created_at.desc()],
    }[sort]
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    rows = db.execute(stmt.order_by(*order).limit(limit).offset(offset)).all()

    ids = [u.id for u, _n in rows]
    with_push = set(db.scalars(
        select(PushSubscription.user_id).where(PushSubscription.user_id.in_(ids)).distinct()
    )) if ids else set()
    codes: dict[int, list[str]] = {}
    if ids:
        for uid, code in db.execute(
            select(PlusCodeRedemption.user_id, PlusCode.code)
            .join(PlusCode, PlusCode.id == PlusCodeRedemption.code_id)
            .where(PlusCodeRedemption.user_id.in_(ids))
            .order_by(PlusCodeRedemption.redeemed_at)
        ):
            codes.setdefault(uid, []).append(code)

    users = []
    for u, n in rows:
        st = billing.status(u)
        users.append({
            "id": u.id,
            "email": u.email,
            "created_at": _iso(u.created_at),
            "last_active_at": _iso(u.last_active_at),
            "entries": n,
            "notifications": u.id in with_push,
            "plus": st["reason"],  # free / admin / subscription / code / trial / None
            "plan": st["plan"],
            "renews_at": st["renews_at"],
            "code_until": st["code_until"],
            "code_forever": st["code_forever"],
            "trial_ends_at": st["trial_ends_at"],
            "codes": codes.get(u.id, []),
        })
    return {"total": total, "users": users}
