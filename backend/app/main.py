from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config.settings import ConfigurationError, settings
from app.core.logging import configure_logging, get_logger
from app.database.mongodb import (
    close_mongodb_connection,
    connect_to_mongodb,
    ensure_indexes,
)
from app.intelligence.github_client import close_http_client
from app.intelligence.jobs import resume_pending_jobs
from app.routes.ai import router as ai_router
from app.routes.auth import router as auth_router
from app.routes.repositories import router as repositories_router
from app.routes.repository_chat import router as repository_chat_router
from app.routes.repository_intelligence import router as repository_intelligence_router

configure_logging()
logger = get_logger("main")

# Fail fast on invalid/missing configuration before serving any traffic.
settings.validate()


@asynccontextmanager
async def lifespan(app: FastAPI):
    await connect_to_mongodb()
    await ensure_indexes()
    await resume_pending_jobs()

    from app.intelligence.file_analysis_scheduler import (
        configure_scheduler,
        scheduler,
    )

    configure_scheduler(settings.file_analysis_max_concurrent)
    await scheduler.start()

    yield

    await scheduler.stop()
    await close_http_client()
    await close_mongodb_connection()


app = FastAPI(
    title="GitScrapper API",
    description="AI-powered GitHub repository intelligence platform",
    version="2.0.0",
    lifespan=lifespan,
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


app.include_router(auth_router)
app.include_router(ai_router)
app.include_router(repositories_router)
app.include_router(repository_chat_router)
app.include_router(repository_intelligence_router)


@app.get("/")
async def root():
    return {
        "message": "GitScrapper API is running",
    }


@app.get("/health")
async def health():
    return {
        "status": "healthy",
    }
