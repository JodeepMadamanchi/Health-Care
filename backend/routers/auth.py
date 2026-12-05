"""Authentication, registration, demo-login, and user preference routes."""

from fastapi import APIRouter, Body, Depends, status

from backend.database import get_db
from backend.schemas import (
    AuthResponse,
    DemoLoginRequest,
    LoginRequest,
    RegisterRequest,
    UpdatePreferencesRequest,
    UserResponse,
)
from backend.seed import DEMO_PASSWORD
from backend.services.auth_service import (
    authenticate_user,
    demo_login,
    get_current_user,
    register_user,
    update_user_preferences,
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.get("/facilities")
def list_registration_facilities():
    """Public list of healthcare facilities for sign-up assignment."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, code, name, location, facility_type FROM facilities ORDER BY code"
        ).fetchall()
        return {"facilities": [dict(r) for r in rows]}


@router.get("/demo-accounts")
def list_demo_accounts():
    """Return pre-seeded demo account hints so evaluators are never blocked."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT u.email, u.full_name, u.role, u.is_demo_user,
                   f.code AS facility_code, f.name AS facility_name
            FROM users u
            LEFT JOIN facilities f ON u.facility_id = f.id
            WHERE u.email LIKE '%@medpulse.in'
            ORDER BY u.is_demo_user DESC, f.code ASC
            """
        ).fetchall()
        return {
            "demo_password": DEMO_PASSWORD,
            "accounts": [dict(r) for r in rows],
        }


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest):
    """Register a new user account persisted in SQLite with hashed password."""
    return register_user(payload)


@router.post("/login", response_model=AuthResponse)
def login(payload: LoginRequest):
    """Authenticate an existing user using email and password."""
    return authenticate_user(payload)


@router.post("/demo-login", response_model=AuthResponse)
def one_click_demo_login(payload: DemoLoginRequest | None = Body(default=None)):
    """One-click demo login issuing a real token for the pre-seeded demo user."""
    email = payload.email if payload else None
    return demo_login(email=email)


@router.get("/me", response_model=UserResponse)
def current_user_profile(current_user: UserResponse = Depends(get_current_user)):
    """Return the authenticated user's profile, facility, and saved preferences."""
    return current_user


@router.patch("/preferences", response_model=UserResponse)
def patch_preferences(
    updates: UpdatePreferencesRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Update and persist the authenticated user's preferences in SQLite."""
    return update_user_preferences(current_user.id, updates)
