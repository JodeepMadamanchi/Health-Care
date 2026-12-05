"""FastAPI application entrypoint for MedPulse AI."""

from __future__ import annotations

from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.config import FRONTEND_DIR, get_allowed_origins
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

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def security_and_cache_headers(request: Request, call_next):
    """Attach security headers and appropriate Cache-Control headers."""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "connect-src 'self' https://medpulse-ai-psg4.onrender.com"
    )
    path = request.url.path
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif path.startswith("/static/") and (path.endswith(".js") or path.endswith(".css")):
        response.headers["Cache-Control"] = "public, max-age=3600"
    return response

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """Return structured JSON 422 validation errors without exposing internal paths."""
    errors = [
        {"loc": list(err.get("loc", [])), "msg": err.get("msg", "Invalid value"), "type": err.get("type", "value_error")}
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={"detail": errors, "error_code": "VALIDATION_ERROR"},
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Return consistent JSON error payload for HTTPException responses."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "error_code": f"HTTP_{exc.status_code}"},
    )


@app.exception_handler(HTTPException)
async def fastapi_http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
    """Return consistent JSON error payload for FastAPI HTTPException responses."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "error_code": f"HTTP_{exc.status_code}"},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(_: Request, __: Exception) -> JSONResponse:
    """Prevent leaking tracebacks, file paths, or SQLite internals on 500 errors."""
    return JSONResponse(
        status_code=500,
        content={"detail": "An unexpected internal server error occurred.", "error_code": "INTERNAL_SERVER_ERROR"},
    )


app.include_router(auth.router)
app.include_router(inventory.router)
app.include_router(intelligence.router)
app.include_router(transfers.router)
app.include_router(operations.router)
app.include_router(audit.router)


@app.get("/health", tags=["Health"])
@app.get("/api/health", tags=["Health"])
def health_check() -> dict[str, object]:
    """Verify FastAPI and SQLite database connectivity."""
    with get_db() as conn:
        conn.execute("SELECT 1").fetchone()
        fac_cnt = conn.execute("SELECT COUNT(*) AS c FROM facilities").fetchone()["c"]
        med_cnt = conn.execute("SELECT COUNT(*) AS c FROM medicines").fetchone()["c"]
    return {"status": "healthy", "database": "connected", "facilities": fac_cnt, "medicines": med_cnt}


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def serve_spa():
        return FileResponse(str(FRONTEND_DIR / "index.html"))
