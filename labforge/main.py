from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from labforge import __version__
from labforge.api import router as api_router
from labforge.config import Settings
from labforge.db import make_engine
from labforge.monitor.sweep import Monitor
from labforge.web import router as web_router
from labforge.web_iac import router as iac_router
from labforge.web_rigs import router as rigs_router
from labforge.web_alerts import router as alerts_router
from labforge.web_builds import autofix_router
from labforge.web_builds import router as builds_router
from labforge.web_cra import router as cra_router
from labforge.web_release import router as release_router
from labforge.metrics import router as metrics_router

log = logging.getLogger("labforge")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = make_engine(settings.db_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not settings.api_token:
            log.warning("LABFORGE_API_TOKEN is not set: API writes and agent reports are unauthenticated")
        task = asyncio.create_task(Monitor(engine, settings).run_forever()) if settings.monitor_enabled else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="LabForge", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.include_router(api_router, prefix="/api/v1")
    app.include_router(web_router)
    app.include_router(iac_router)
    app.include_router(rigs_router)
    app.include_router(alerts_router)
    app.include_router(builds_router)
    app.include_router(autofix_router)
    app.include_router(cra_router)
    app.include_router(release_router)
    app.include_router(metrics_router)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    @app.middleware("http")
    async def sso_gate(request, call_next):
        # Behind an SSO proxy every page needs a signed-in user; the API and /metrics use tokens.
        path = request.url.path
        if settings.auth_header and not path.startswith(("/api/", "/static/", "/metrics", "/docs", "/openapi")) \
                and not request.headers.get(settings.auth_header):
            from fastapi.responses import PlainTextResponse

            return PlainTextResponse("Sign in through the SSO proxy.", status_code=401)
        return await call_next(request)
    return app
