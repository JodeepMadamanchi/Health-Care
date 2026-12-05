"""FastAPI application entrypoint for MedPulse AI."""

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.config import FRONTEND_DIR
from backend.database import get_db
from backend.routers import audit, auth, intelligence, inventory, operations, transfers
from backend.seed import seed_database


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialize SQLite schema and idempotently seed Indian hospital supply data."""
    seed_database()
    yield


app = FastAPI(
    title="MedPulse AI",
    description="AI-Powered Last-Mile Medicine Supply Intelligence Platform",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(inventory.router)
app.include_router(intelligence.router)
app.include_router(transfers.router)
app.include_router(operations.router)
app.include_router(audit.router)


@app.get("/api/health", tags=["Health"])
def health_check():
    """Verify FastAPI and SQLite persistence health."""
    with get_db() as conn:
        fac_cnt = conn.execute("SELECT COUNT(*) AS c FROM facilities").fetchone()["c"]
        med_cnt = conn.execute("SELECT COUNT(*) AS c FROM medicines").fetchone()["c"]
    return {"status": "healthy", "facilities": fac_cnt, "medicines": med_cnt}


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def serve_spa():
        return FileResponse(str(FRONTEND_DIR / "index.html"))
