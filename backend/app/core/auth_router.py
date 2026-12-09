from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.core.audit import audit
from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.core.deps import Principal, get_principal
from backend.app.core.errors import AppError
from backend.app.integrations import supabase_admin
from backend.app.models import Mentor, User
from backend.app.students.service import iso

router = APIRouter()


@router.get("/config")
def public_config():
    """Non-secret, public configuration the login screen needs."""
    return {
        "google_oauth": settings.GOOGLE_OAUTH_ENABLED,
        "allowed_domains": settings.ALLOWED_EMAIL_DOMAINS,
        "demo_domain": settings.DEMO_EMAIL_DOMAIN,
        "environment": settings.ENVIRONMENT,
        "period": settings.SCORING_PERIOD,
    }


@router.get("/me")
def me(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    u = p.user
    mentor = db.scalar(select(Mentor).where(Mentor.user_id == u.id)) if p.role == "mentor" else None
    return {
        "id": u.id,
        "email": u.email,
        "full_name": u.full_name,
        "role": p.role,
        "avatar_url": u.avatar_url,
        "phone": u.phone,
        "department": {"id": u.department.id, "code": u.department.code, "name": u.department.name} if u.department else None,
        "student_id": p.student_id,
        "mentor_id": mentor.id if mentor else None,
        "is_synthetic": u.is_synthetic,
        "last_login_at": iso(u.last_login_at),
    }


class FirstSignInIn(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=72)


_BAD_CREDENTIALS = "That email and password don't match. Check for typos and try again."


@router.post("/first-sign-in")
def first_sign_in(body: FirstSignInIn, request: Request, db: Session = Depends(get_db)):
    """First sign-in for a profile that has no login yet (imported or added by an
    admin): if the password is the default for the profile's role, create the
    login with that password; the person must then choose their own.

    Every refusal returns the same message as a wrong password, so this cannot be
    used to find out which emails exist. An existing login is never touched."""
    email = body.email.strip().lower()
    u = db.scalar(select(User).where(func.lower(User.email) == email))
    default = settings.default_password(u.role) if u else ""
    domain_ok = not settings.ALLOWED_EMAIL_DOMAINS or email.rsplit("@", 1)[-1] in [d.lower() for d in settings.ALLOWED_EMAIL_DOMAINS]
    if (u is None or not u.is_active or u.is_synthetic or u.auth_user_id or not default or not domain_ok
            or not hmac.compare_digest(body.password.encode(), default.encode())):
        raise AppError(401, "invalid_credentials", _BAD_CREDENTIALS)
    try:
        auth_user = supabase_admin.create_auth_user(email, default, full_name=u.full_name, role=u.role, must_change_password=True)
    except supabase_admin.AuthUserExists:
        # A login already exists for this email (e.g. from before a data reset):
        # the person signs in with that password, and the first sign-in links it.
        raise AppError(401, "invalid_credentials", _BAD_CREDENTIALS) from None
    except supabase_admin.IntegrationUnavailable as exc:
        raise AppError(503, "auth_admin_unavailable", "Sign-in is not available right now") from exc
    except supabase_admin.SupabaseError as exc:
        raise AppError(502, "auth_admin_error", "Sign-in is not available right now") from exc
    u.auth_user_id = auth_user["id"]
    db.commit()
    audit(db, u.id, "first_sign_in_default_password", "user", u.id, {"role": u.role}, request)
    return {"ok": True}
