from datetime import datetime, timezone
from time import perf_counter
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.auth.router import get_current_user
from backend.app.models.user import User
from backend.app.models.student import Student
from backend.app.models.meeting import Meeting
from backend.app.admin import schemas
from backend.app.scoring.router import recalculation_status, run_recalculation

router = APIRouter()


@router.get("/compliance-export", response_model=schemas.ComplianceReport)
def get_compliance_report(
    department: str,
    accreditation_type: str = "NAAC",  # NAAC or NBA
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
) -> Any:
    """
    Generate student success and mentoring logs summary reports for accreditation (NAAC/NBA).
    """
    if current_user.role not in ["HOD", "Admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admins or HODs can export accreditation reports"
        )
        
    students = db.query(Student).filter(Student.department == department).all()
    total_students = len(students)
    
    # Calculate risk counts
    risk_summary = {"Green": 0, "Amber": 0, "Coral": 0}
    for s in students:
        if s.risk_status in risk_summary:
            risk_summary[s.risk_status] += 1
            
    # Count meeting logs (completed meetings)
    meetings_count = db.query(Meeting).filter(
        Meeting.status == "Completed"
    ).count()
    
    return {
        "department": department,
        "academic_year": "2025-2026",
        "generated_at": datetime.now(timezone.utc),
        "total_students": total_students,
        "risk_summary": risk_summary,
        "mentoring_meetings_logged": meetings_count,
        "accreditation_type": accreditation_type
    }


@router.post("/user-action", status_code=status.HTTP_200_OK)
def perform_user_action(
    action_in: schemas.UserMgmtAction,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
) -> Any:
    """
    Enable/disable users or modify roles (Admin only).
    """
    if current_user.role != "Admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admins can perform user management tasks"
        )
        
    target_user = db.query(User).filter(User.id == action_in.user_id).first()
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Target user not found"
        )
        
    if action_in.action == "activate":
        target_user.is_active = True
    elif action_in.action == "deactivate":
        target_user.is_active = False
    elif action_in.action == "change_role":
        if action_in.target_role not in ["Student", "Mentor", "HOD", "Admin"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid target role"
            )
        target_user.role = action_in.target_role
        
    db.commit()
    return {"message": f"Successfully performed action '{action_in.action}' on User ID {action_in.user_id}"}


def require_admin(current_user: User) -> None:
    if current_user.role != "Admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admins can manage integrations",
        )


@router.get("/integrations")
def get_integrations(
    current_user: User = Depends(get_current_user),
) -> Any:
    require_admin(current_user)
    return {
        "cron": {
            "configured": settings.CRON_ENABLED,
            "enabled": settings.CRON_ENABLED,
            "interval_minutes": settings.CRON_INTERVAL_MINUTES,
            "last_run_at": recalculation_status["last_run_at"],
            "last_status": recalculation_status["last_status"],
            "last_processed_count": recalculation_status["last_processed_count"],
            "last_error": recalculation_status["last_error"],
        },
        "oauth": {
            "configured": bool(settings.OAUTH_CLIENT_ID and settings.OAUTH_CLIENT_SECRET),
            "provider": settings.OAUTH_PROVIDER,
        },
        "llm": {
            "configured": bool(settings.LLM_API_KEY),
            "provider": settings.LLM_PROVIDER,
            "model": settings.LLM_MODEL,
        },
    }


@router.post("/integrations/cron/run")
def run_cron_now(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Any:
    require_admin(current_user)
    try:
        processed_count = run_recalculation(db)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Cron recalculation failed",
        ) from exc

    return {
        "status": recalculation_status["last_status"],
        "processed_count": processed_count,
        "ran_at": recalculation_status["last_run_at"],
    }


@router.post("/integrations/llm/test")
async def test_llm(
    current_user: User = Depends(get_current_user),
) -> Any:
    require_admin(current_user)
    provider = settings.LLM_PROVIDER.lower()
    model = settings.LLM_MODEL
    if not settings.LLM_API_KEY:
        return {"ok": False, "provider": provider, "model": model, "latency_ms": 0, "error": "LLM_API_KEY is not configured"}

    if provider in {"gemini", "google"}:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{quote(model, safe='')}:generateContent"
        headers = {"x-goog-api-key": settings.LLM_API_KEY}
        body = {"contents": [{"parts": [{"text": "ping"}]}]}
    elif provider == "openai":
        url = "https://api.openai.com/v1/chat/completions"
        headers = {"Authorization": f"Bearer {settings.LLM_API_KEY}"}
        body = {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1}
    else:
        return {"ok": False, "provider": provider, "model": model, "latency_ms": 0, "error": "Unsupported LLM provider"}

    started_at = perf_counter()
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(url, headers=headers, json=body)
        latency_ms = round((perf_counter() - started_at) * 1000)
        if response.is_success:
            return {"ok": True, "provider": provider, "model": model, "latency_ms": latency_ms, "error": None}
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "latency_ms": latency_ms,
            "error": f"Provider returned HTTP {response.status_code}",
        }
    except httpx.HTTPError as exc:
        latency_ms = round((perf_counter() - started_at) * 1000)
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "latency_ms": latency_ms,
            "error": f"Provider request failed ({type(exc).__name__})",
        }
