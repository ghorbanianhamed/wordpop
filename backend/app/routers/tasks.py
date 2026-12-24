"""Run the notification scheduler when an outside service (e.g. UptimeRobot) calls a
secret URL every few minutes. This is more punctual than GitHub's scheduled jobs, and
the same visits keep the free web server awake.

The visits come every 5 minutes, but reminders are usually due far less often. After each
run WordPop remembers when the next reminder can be due and leaves the database alone until
then, so the database (Neon) can go to sleep in between instead of using its free monthly
hours around the clock. Any other use of the API (signing in, adding words, changing the
reminder settings) makes the next visit check again, in case that brought a reminder forward."""

import logging
import secrets
import threading
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, HTTPException, status

from ..config import get_settings
from ..db import SessionLocal
from ..notifications import utcnow

router = APIRouter(prefix="/api/tasks", tags=["tasks"])
log = logging.getLogger("wordpop.tasks")
_running = threading.Lock()
# No reminder can be due before this time; None means "check on the next visit".
_quiet_until: datetime | None = None
_wakes = 0  # counts wake() calls, so a run can tell whether one came in while it ran


def wake() -> None:
    """Something changed that may bring a reminder forward: check on the next visit."""
    global _quiet_until, _wakes
    _wakes += 1
    _quiet_until = None


def is_quiet(now: datetime | None = None) -> bool:
    return _quiet_until is not None and (now or utcnow()) < _quiet_until


def _run_scheduler() -> None:
    from ..scheduler import run_once  # imported here to avoid a circular import

    global _quiet_until
    if not _running.acquire(blocking=False):
        return  # a run is already in progress
    try:
        wakes = _wakes
        with SessionLocal() as db:
            stats = run_once(db)
        log.info("Scheduler run: %s", stats)
        if wakes == _wakes:  # nothing changed while the run was going
            _quiet_until = stats["next_check"]
    except Exception:
        log.exception("Scheduler run failed")
    finally:
        _running.release()


@router.api_route("/send-notifications", methods=["GET", "HEAD", "POST"])
def send_notifications(key: str, background: BackgroundTasks):
    expected = get_settings().cron_secret
    if not expected or not secrets.compare_digest(key, expected):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    if is_quiet():
        return {"ok": True, "skipped": "no reminder is due yet"}
    background.add_task(_run_scheduler)
    return {"ok": True}
