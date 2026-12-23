"""FastAPI application entrypoint serving REST APIs and Next.js static export (web/out)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from .chat_routes import router as chat_router
from .config import ROOT_DIR, load_settings
from .db import get_db, get_engine, get_session_factory, init_db
from .demo_seed import seed_demo_conversations
from .eval_routes import router as eval_router
from .job_routes import jobs_poll_router, router as job_router
from .llm import get_llm_status
from .ops_routes import router as ops_router
from .pii import install_log_filter
from .voice_routes import router as voice_router
from .webhook_routes import router as webhook_router

logger = logging.getLogger("dellivery.main")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    install_log_filter()
    try:
        init_db()
        if load_settings().seed_demo_data:
            with get_session_factory()() as session:
                seed_demo_conversations(session)
    except Exception as exc:
        logger.warning("Database initialization warning: %s", exc)
    yield


def create_app() -> FastAPI:
    install_log_filter()
    settings = load_settings()

    application = FastAPI(
        title="Dellivery NDR Rescue API",
        version="1.0.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    origins = [o.strip() for o in (settings.allowed_origins or []) if o and o.strip()]
    if not origins:
        origins = ["*"]
    allow_creds = "*" not in origins

    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_creds,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.get("/api/health")
    def health_check(db: Session = Depends(get_db)) -> dict[str, Any]:
        cfg = load_settings()
        dialect = get_engine().dialect.name
        llm_status = get_llm_status(db, cfg)
        ephemeral_warning = (
            "SQLite on Vercel serverless filesystem (/tmp) is ephemeral; configure DATABASE_URL with Neon Postgres for durable persistence."
            if cfg.is_ephemeral_db
            else None
        )
        return {
            "status": "ok",
            "db_dialect": dialect,
            "is_ephemeral_db": bool(cfg.is_ephemeral_db),
            "ephemeral_warning": ephemeral_warning,
            "llm_mode": llm_status["mode"],
            "openai_configured": bool(llm_status["api_key_configured"]),
            "primary_model": llm_status["primary_model"],
            "escalation_model": llm_status["escalation_model"],
            "fast_model": llm_status["fast_model"],
            "escalation_enabled": bool(llm_status["enable_astra_escalation"]),
            "eval_hooks_enabled": bool(cfg.enable_eval_hooks),
            "budget": {
                "spent_usd": llm_status["spent_usd"],
                "spent_inr": llm_status["spent_inr"],
                "cap_usd": llm_status["max_spend_usd"],
                "remaining_usd": llm_status["remaining_usd"],
                "tripped": bool(llm_status["breaker_open"]),
            },
        }

    application.include_router(eval_router)
    application.include_router(ops_router)
    application.include_router(chat_router)
    application.include_router(voice_router)
    application.include_router(webhook_router)
    application.include_router(job_router)
    application.include_router(jobs_poll_router)

    # Guarantee unknown /api/* paths return JSON 404, never SPA index.html
    @application.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    def api_not_found(rest: str) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": f"API endpoint not found: /api/{rest}"})

    web_out = Path(ROOT_DIR) / "web" / "out"
    next_assets = web_out / "_next"
    if next_assets.is_dir():
        application.mount("/_next", StaticFiles(directory=str(next_assets)), name="next_assets")

    def _resolve_static_html(rel_path: str) -> Path | None:
        base = (Path(ROOT_DIR) / "web" / "out").resolve()
        if not base.is_dir():
            return None
        clean = rel_path.strip("/")
        if not clean:
            idx = base / "index.html"
            return idx if idx.is_file() else None

        candidate = (base / clean).resolve()
        if not candidate.is_relative_to(base):
            return None
        if candidate.is_file():
            return candidate
        nested_index = candidate / "index.html"
        if nested_index.is_relative_to(base) and nested_index.is_file():
            return nested_index
        html_sibling = (base / f"{clean}.html").resolve()
        if html_sibling.is_relative_to(base) and html_sibling.is_file():
            return html_sibling
        return None

    @application.get("/", include_in_schema=False)
    def serve_root() -> FileResponse:
        target = _resolve_static_html("")
        if target is None:
            raise HTTPException(status_code=404, detail="Frontend build (web/out) not found")
        return FileResponse(str(target))

    @application.get("/{full_path:path}", include_in_schema=False)
    def serve_static_or_spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/") or full_path == "api":
            raise HTTPException(status_code=404, detail="API endpoint not found")
        if ".." in Path(full_path).parts or "\\" in full_path:
            raise HTTPException(status_code=404, detail="Not found")
        target = _resolve_static_html(full_path)
        if target is not None:
            return FileResponse(str(target))
        fallback = _resolve_static_html("")
        if fallback is not None and "." not in Path(full_path).name:
            return FileResponse(str(fallback))
        raise HTTPException(status_code=404, detail="Not found")

    return application


app = create_app()
