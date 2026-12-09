from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.core.database import Base
from backend.app.features.availability import (
    require_feature_configured,
    resolve_feature_availability,
)
from backend.app.integrations import llm
from backend.app.models import Department, Mentor, Student, User
from backend.tests.conftest import as_student


INSTITUTIONAL_FEATURES = (
    "attendance",
    "academics",
    "placement",
    "student_signal",
    "mentor_risk_insights",
)


def test_availability_without_database_context_defaults_to_coming_soon(monkeypatch):
    monkeypatch.setattr(llm, "get_provider", lambda: None)
    features = resolve_feature_availability()

    for key in INSTITUTIONAL_FEATURES:
        assert features[key]["status"] == "coming_soon"


def test_empty_database_keeps_institutional_features_coming_soon(monkeypatch):
    monkeypatch.setattr(llm, "get_provider", lambda: None)
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    try:
        with Session(engine) as db:
            features = resolve_feature_availability(db)
            for key in INSTITUTIONAL_FEATURES:
                assert features[key]["status"] == "coming_soon"

            try:
                require_feature_configured("student_signal", db)
            except Exception as exc:
                assert getattr(exc, "status_code", None) == 503
                assert getattr(exc, "code", None) == "feature_unavailable"
            else:
                raise AssertionError("Unavailable feature should be blocked")
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_ai_companion_availability_tracks_existing_provider_configuration(monkeypatch):
    monkeypatch.setattr(llm, "get_provider", lambda: object())
    assert resolve_feature_availability(
    )["ai_companion"]["status"] == "configured"


def test_ai_companion_is_not_marked_configured_without_provider(monkeypatch):
    monkeypatch.setattr(llm, "get_provider", lambda: None)
    assert resolve_feature_availability(
    )["ai_companion"]["status"] == "coming_soon"


def test_feature_availability_endpoint_reflects_seeded_institutional_data(as_student, monkeypatch):
    monkeypatch.setattr(llm, "get_provider", lambda: object())
    response = as_student.get("/api/v1/features/availability")

    assert response.status_code == 200
    payload = response.json()
    for key in INSTITUTIONAL_FEATURES:
        assert payload["features"][key]["status"] == "configured"

    assert payload["features"]["ai_companion"]["status"] == "configured"
    serialized = str(payload).lower()
    assert "api_key" not in serialized
    assert "base_url" not in serialized
    assert "anthropic" not in serialized


def test_mentor_dashboard_keeps_mentoring_data_when_risk_insights_are_unavailable(
    as_mentor, monkeypatch
):
    import backend.app.mentoring.router as mentoring_router

    monkeypatch.setattr(
        mentoring_router,
        "resolve_feature_availability",
        lambda db: {
            "mentor_risk_insights": {
                "status": "coming_soon",
                "label": "Mentor risk insights",
                "message": "Risk insights are coming soon.",
            }
        },
    )

    response = as_mentor.get("/api/v1/mentoring/dashboard")
    assert response.status_code == 200
    payload = response.json()

    assert payload["risk_insights_available"] is False
    assert payload["kpis"]["mentees"] > 0
    assert payload["kpis"]["avg_score"] is None
    assert payload["kpis"]["open_alerts"] == 0
    assert payload["kpis"]["high_alerts"] == 0
    assert payload["attention"] == []
    assert payload["alerts"] == []
    assert "upcoming" in payload
    assert "recent_logs" in payload


def test_mentor_roster_hides_risk_metrics_but_keeps_mentee_identity(
    as_mentor, monkeypatch
):
    import backend.app.students.router as students_router

    monkeypatch.setattr(
        students_router,
        "resolve_feature_availability",
        lambda db: {
            "mentor_risk_insights": {
                "status": "coming_soon",
                "label": "Mentor risk insights",
                "message": "Risk insights are coming soon.",
            }
        },
    )

    response = as_mentor.get("/api/v1/students")
    assert response.status_code == 200
    payload = response.json()
    assert payload["items"]

    row = payload["items"][0]
    assert row["name"]
    assert row["score"] is None
    assert row["band"] == "insufficient_data"
    assert row["delta"] is None
    assert row["attendance_pct"] is None
    assert row["open_alerts"] == 0
    assert row["high_alerts"] == 0
    assert row["active_backlogs"] == 0
    assert row["sparkline"] == []


def test_student_and_mentor_feature_apis_return_503_when_data_is_unavailable(
    as_student, as_mentor, as_admin, monkeypatch
):
    import backend.app.features.availability as availability_module

    def unavailable(_db):
        return {
            "placement": {
                "status": "coming_soon",
                "label": "Placement",
                "message": "Placement data is coming soon.",
            },
            "student_signal": {
                "status": "coming_soon",
                "label": "Student Success Signal",
                "message": "The four pillars are not ready.",
            },
            "mentor_risk_insights": {
                "status": "coming_soon",
                "label": "Mentor risk insights",
                "message": "Risk data is coming soon.",
            },
        }

    monkeypatch.setattr(
        availability_module,
        "resolve_feature_availability",
        unavailable,
    )

    # Students can create their first placement profile even before launch.
    placement = as_student.put(
        "/api/v1/students/me/placement",
        json={"skills": ["Python"]},
    )
    assert placement.status_code == 200

    student_id = as_student.get("/api/v1/auth/me").json()["student_id"]
    score = as_student.get(f"/api/v1/scoring/students/{student_id}")
    assert score.status_code == 503
    assert score.json()["error"]["code"] == "feature_unavailable"

    alerts = as_mentor.get("/api/v1/alerts")
    assert alerts.status_code == 503
    assert alerts.json()["error"]["code"] == "feature_unavailable"

    # Admin access remains unchanged by the mentor-only risk gate.
    admin_alerts = as_admin.get("/api/v1/alerts")
    assert admin_alerts.status_code == 200


def test_insufficient_data_does_not_enable_mentor_risk_insights(monkeypatch):
    monkeypatch.setattr(llm, "get_provider", lambda: None)

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    try:
        with Session(engine) as db:
            department = Department(code="TEST", name="Test Department")
            db.add(department)
            db.flush()

            user = User(
                email="mentor@test.local",
                full_name="Test Mentor",
            )
            db.add(user)
            db.flush()

            mentor = Mentor(
                user_id=user.id,
                department_id=department.id,
            )
            db.add(mentor)
            db.flush()

            student = Student(
                usn="TEST001",
                full_name="Test Student",
                department_id=department.id,
                semester=1,
                mentor_id=mentor.id,
                risk_category="insufficient_data",
            )
            db.add(student)
            db.flush()

            features = resolve_feature_availability(db)

            assert features["mentor_risk_insights"]["status"] == "coming_soon"
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
