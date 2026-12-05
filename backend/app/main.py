import logging
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from backend.app.core.config import settings
from backend.app.core.database import SessionLocal
from backend.app.auth.router import router as auth_router
from backend.app.students.router import router as students_router
from backend.app.scoring.router import recalculation_status, router as scoring_router, run_recalculation
from backend.app.mentoring.router import router as mentoring_router
from backend.app.admin.router import router as admin_router

logger = logging.getLogger(__name__)


def run_scheduled_recalculation() -> None:
    db = SessionLocal()
    try:
        run_recalculation(db)
    except Exception:
        logger.exception("Scheduled score recalculation failed")
        recalculation_status["last_error"] = recalculation_status.get("last_error") or "Scheduled recalculation failed"
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    scheduler = None
    if settings.CRON_ENABLED:
        scheduler = BackgroundScheduler(timezone="UTC")
        scheduler.add_job(
            run_scheduled_recalculation,
            "interval",
            minutes=settings.CRON_INTERVAL_MINUTES,
            id="score-recalculation",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        scheduler.start()
        app.state.cron_scheduler = scheduler
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)


app = FastAPI(
    title=settings.PROJECT_NAME,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(SessionMiddleware, secret_key=settings.SECRET_KEY, same_site="lax")

# Set all CORS enabled origins
if settings.BACKEND_CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[str(origin) for origin in settings.BACKEND_CORS_ORIGINS],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

# Expose a simple health check
@app.get("/", tags=["Health"])
def health_check():
    return {
        "status": "healthy",
        "project": settings.PROJECT_NAME,
        "version": "0.1.0"
    }

# Include routers,
app.include_router(auth_router, prefix=f"{settings.API_V1_STR}/auth", tags=["Team A - Auth"])
app.include_router(students_router, prefix=f"{settings.API_V1_STR}/students", tags=["Team A - Students"])
app.include_router(scoring_router, prefix=f"{settings.API_V1_STR}/scoring", tags=["Team B - Success Score"])
app.include_router(mentoring_router, prefix=f"{settings.API_V1_STR}/mentoring", tags=["Team B - Mentoring & Roster"])
app.include_router(admin_router, prefix=f"{settings.API_V1_STR}/admin", tags=["Team C - Administration"])
