"""FastAPI application: JSON API under /api, the PWA served from /."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="WordPop API", version=__version__, lifespan=lifespan)

ROUTERS = (
    auth, transfer, images, words, categories, me, quiz, push, starter, admin, tasks, tts, billing, codes, ai,
)
for r in ROUTERS:
    app.include_router(r.router)

log = logging.getLogger("wordpop")


@app.middleware("http")
async def wake_scheduler(request: Request, call_next):
    """Someone is using the app (adding words, changing reminder settings, ...): that may
    bring a reminder forward, so the next scheduler visit checks the database again."""
    path = request.url.path
    if path.startswith("/api/") and not path.startswith("/api/tasks/") and path != "/api/health":
        tasks.wake()
    return await call_next(request)


@app.exception_handler(OperationalError)
async def database_unavailable(request: Request, exc: OperationalError):
    """The database can't be reached (e.g. Neon paused it at its free monthly limit). Say so
    plainly instead of a bare 500, which the app would mistake for the server waking up."""
    log.error("Database unavailable: %s", exc.orig or exc)
    return JSONResponse(
        {"detail": "WordPop can't reach its database right now. Please try again later."},
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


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
