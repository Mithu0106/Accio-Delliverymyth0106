"""FastAPI application entrypoint for Dellivery NDR Rescue."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.agent.orchestrator import ConversationOrchestrator
from app.ai.fallback import FallbackProvider
from app.ai.gemini import GeminiProvider
from app.api import chat, eval as eval_api, ops
from app.config import Settings, get_settings
from app.db import Database
from app.security_logging import configure_logging
from app.tms.client import TmsClient
from app.tms.writeback import WritebackService


def create_app(
    settings: Settings | None = None,
    *,
    tms_client: TmsClient | None = None,
    llm_provider=None,
    reference_now_fn=None,
) -> FastAPI:
    configure_logging()
    cfg = settings or get_settings()
    db = Database(cfg.database_path, url=cfg.database_url)
    owns_tms = tms_client is None
    client = tms_client or TmsClient(
        base_url=cfg.tms_base_url,
        default_api_key=cfg.tms_api_key,
        max_rpm=cfg.tms_rate_limit_rpm,
        timeout_seconds=cfg.tms_timeout_seconds,
        max_retries=cfg.tms_max_retries,
    )
    writeback = WritebackService(db, client)

    if llm_provider is not None:
        provider = llm_provider
        owns_provider = False
    elif cfg.llm_provider.lower() == "gemini" and cfg.gemini_api_key.strip():
        provider = GeminiProvider(
            api_key=cfg.gemini_api_key,
            model=cfg.gemini_model,
            input_rate_per_1m=cfg.gemini_input_inr_per_1m,
            output_rate_per_1m=cfg.gemini_output_inr_per_1m,
            min_interval_seconds=0.5,
            max_retries=2,
        )
        owns_provider = True
    else:
        provider = FallbackProvider()
        owns_provider = False

    orchestrator = ConversationOrchestrator(
        db=db,
        tms_client=client,
        writeback=writeback,
        llm_provider=provider,
        reference_now_fn=reference_now_fn,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        if owns_tms:
            await client.aclose()
        if owns_provider and hasattr(provider, "aclose"):
            await provider.aclose()

    app = FastAPI(title="Dellivery NDR Rescue API", version="0.1.0", lifespan=lifespan)
    app.state.settings = cfg
    app.state.db = db
    app.state.tms_client = client
    app.state.writeback = writeback
    app.state.orchestrator = orchestrator

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "eval_mode": cfg.eval_mode,
            "llm_provider": provider.name,
            "database": db.backend,
        }

    app.include_router(eval_api.router)
    app.include_router(chat.router)
    app.include_router(ops.router)

    # Serve built React frontend when deployed as a single service (e.g., on Render)
    dist_dir = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    if (dist_dir / "index.html").is_file():
        @app.get("/", include_in_schema=False)
        async def serve_spa_root():
            return FileResponse(dist_dir / "index.html")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa_fallback(full_path: str):
            if full_path.startswith(("api/", "health", "docs", "openapi.json")):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = dist_dir / full_path
            if candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist_dir / "index.html")

    return app


app = create_app()
