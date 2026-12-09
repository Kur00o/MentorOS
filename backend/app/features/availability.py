
"""Database-aware, role-safe feature availability.

Institutional features become available when their required data exists
in the database. Student-level completeness is enforced separately by
the relevant service/API.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.core.deps import Principal, get_db, get_principal
from backend.app.core.errors import AppError
from backend.app.integrations import llm
from backend.app.models import (
    AttendanceRecord,
    AttendanceWeekly,
    LmsActivity,
    MarkRecord,
    PlacementProfile,
    SemesterResult,
    Student,
)

router = APIRouter()

FEATURES: dict[str, dict[str, Any]] = {
    "attendance": {
        "label": "Attendance",
        "message": "Attendance information will appear once attendance records have been imported.",
    },
    "academics": {
        "label": "Academics",
        "message": "Academic information will appear once academic records have been imported.",
    },
    "placement": {
        "label": "Placement",
        "message": "Placement information will appear once placement profiles are available.",
    },
    "student_signal": {
        "label": "Student Success Signal",
        "message": "The Student Success Signal requires attendance, academic, LMS and placement data.",
    },
    "mentor_risk_insights": {
        "label": "Mentor risk insights",
        "message": "Mentor risk insights will appear when usable institutional risk data is available.",
    },
}


def _has_rows(db: Session, statement) -> bool:
    return db.scalar(statement.limit(1)) is not None


def resolve_feature_availability(
    db: Session | None = None,
) -> dict[str, dict[str, str]]:
    features = {
        key: {
            "status": "coming_soon",
            "label": value["label"],
            "message": value["message"],
        }
        for key, value in FEATURES.items()
    }

    if db is not None:
        attendance_ready = _has_rows(
            db,
            select(AttendanceRecord).where(AttendanceRecord.total_classes > 0),
        )

        academics_ready = (
            _has_rows(
                db,
                select(MarkRecord).where(MarkRecord.max_marks > 0),
            )
            or _has_rows(db, select(SemesterResult))
            or _has_rows(
                db,
                select(Student).where(Student.sgpa.is_not(None)),
            )
        )

        # A zero-activity LMS row is still a valid engagement record.
        engagement_ready = _has_rows(db, select(LmsActivity))

        # An empty profile is a valid zero-valued placement profile.
        placement_ready = _has_rows(db, select(PlacementProfile))

        features["attendance"]["status"] = (
            "configured" if attendance_ready else "coming_soon"
        )
        features["academics"]["status"] = (
            "configured" if academics_ready else "coming_soon"
        )
        features["placement"]["status"] = (
            "configured" if placement_ready else "coming_soon"
        )

        # Institutional availability requires all four pillars.
        # Individual students are still checked independently by services.
        signal_ready = all((
            attendance_ready,
            academics_ready,
            engagement_ready,
            placement_ready,
        ))

        features["student_signal"]["status"] = (
            "configured" if signal_ready else "coming_soon"
        )

        # Mentor risk insights need at least one rule with usable source data.
        # Existing alerts are deliberately not a readiness source: stale
        # alerts must not keep the feature enabled after source data vanishes.
        weekly_trend_ready = _has_rows(
            db,
            select(AttendanceWeekly.student_id)
            .where(AttendanceWeekly.classes_held > 0)
            .group_by(AttendanceWeekly.student_id)
            .having(func.count() >= 6),
        )
        risk_ready = any((
            attendance_ready,
            weekly_trend_ready,
            _has_rows(
                db,
                select(MarkRecord).where(MarkRecord.max_marks > 0),
            ),
            _has_rows(
                db,
                select(LmsActivity).where(
                    LmsActivity.last_active_at.is_not(None)),
            ),
            _has_rows(db, select(SemesterResult)),
            _has_rows(
                db,
                select(Student).where(Student.score_delta.is_not(None)),
            ),
            _has_rows(
                db,
                select(Student).where(
                    Student.risk_category.in_(("green", "amber", "coral")),
                    Student.mentor_id.is_not(None),
                ),
            ),
        ))

        features["mentor_risk_insights"]["status"] = (
            "configured" if risk_ready else "coming_soon"
        )

    # Preserve the existing AI Companion provider behaviour.
    provider = llm.get_provider()
    features["ai_companion"] = {
        "status": "configured" if provider is not None else "coming_soon",
        "label": "AI Companion",
        "message": (
            ""
            if provider is not None
            else "AI Companion is using its existing grounded mode until an AI provider is configured."
        ),
    }

    return features


@router.get("/availability")
def feature_availability(
    _: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """Expose feature states only; never expose provider or integration settings."""
    return {"features": resolve_feature_availability(db)}


def require_feature_configured(key: str, db: Session) -> None:
    """Enforce data-backed feature availability at protected API boundaries."""
    state = resolve_feature_availability(db).get(key)

    if state is None or state["status"] != "configured":
        label = state["label"] if state else "This feature"
        message = state["message"] if state else f"{label} is unavailable."

        raise AppError(
            503,
            "feature_unavailable",
            message,
        )
