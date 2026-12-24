"""FastAPI application: JSON API under /api, the PWA served from /."""

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError

from . import __version__
from .config import get_settings
from .db import init_db
from .routers import (
    admin,
    ai,
    auth,
    billing,
    categories,
    codes,
    images,
    me,
    push,
    quiz,
    starter,
    tasks,
    transfer,
    tts,
    words,
)

# Show WordPop's own messages (scheduler runs, push errors) in the server logs.
logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s - %(message)s")


log = logging.getLogger("wordpop")
DATABASE_DOWN = "WordPop can't reach its database right now. Please try again later."

_db_ready = False
_db_lock = threading.Lock()


def ensure_db() -> None:
    """Set up the database tables once. Raises OperationalError while the database is down."""
    global _db_ready
    if _db_ready:
        return
    with _db_lock:
        if not _db_ready:
            init_db()
            _db_ready = True


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start even when the database is down (e.g. Neon paused it at its free monthly limit),
    # so a deploy still succeeds: the setup is tried again on the next API request.
    try:
        ensure_db()
    except OperationalError as exc:
        log.error("Database unavailable at start-up, will retry: %s", exc.orig or exc)
    yield


app = FastAPI(title="WordPop API", version=__version__, lifespan=lifespan)

ROUTERS = (
    auth, transfer, images, words, categories, me, quiz, push, starter, admin, tasks, tts, billing, codes, ai,
)
for r in ROUTERS:
    app.include_router(r.router)


@app.middleware("http")
async def wake_scheduler(request: Request, call_next):
    """Someone is using the app (adding words, changing reminder settings, ...): that may
    bring a reminder forward, so the next scheduler visit checks the database again."""
    path = request.url.path
    if path.startswith("/api/") and not path.startswith("/api/tasks/") and path != "/api/health":
        tasks.wake()
    if path.startswith("/api/") and path != "/api/health" and not _db_ready:
        try:
            await run_in_threadpool(ensure_db)
        except OperationalError as exc:
            log.error("Database unavailable: %s", exc.orig or exc)
            return JSONResponse({"detail": DATABASE_DOWN}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    return await call_next(request)


@app.exception_handler(OperationalError)
async def database_unavailable(request: Request, exc: OperationalError):
    """The database can't be reached (e.g. Neon paused it at its free monthly limit). Say so
    plainly instead of a bare 500, which the app would mistake for the server waking up."""
    log.error("Database unavailable: %s", exc.orig or exc)
    return JSONResponse({"detail": DATABASE_DOWN}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


@app.get("/api/health", tags=["meta"])
def health():
    return {"status": "ok", "version": __version__}


frontend = get_settings().frontend_dir


class AppFiles(StaticFiles):
    """The PWA's files. "no-cache" makes browsers check for a newer version (a cheap 304
    when nothing changed) instead of guessing, so an update is never hidden behind an old
    copy in the browser's HTTP cache. The service worker still makes start-up instant."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response

@app.get("/.well-known/assetlinks.json", include_in_schema=False)
def asset_links():
    """Digital Asset Links: tells Android that the WordPop app on Google Play and this website
    belong together, so the app opens full-screen without a browser address bar."""
    s = get_settings()
    if not (s.android_package_name and s.android_cert_fingerprints):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not configured")
    return [{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {
            "namespace": "android_app",
            "package_name": s.android_package_name,
            "sha256_cert_fingerprints": s.android_cert_fingerprints,
        },
    }]


if frontend.exists():

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        # Served from the root so it can control the whole app, and never cached.
        return FileResponse(
            frontend / "sw.js",
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    app.mount("/", AppFiles(directory=frontend, html=True), name="frontend")
