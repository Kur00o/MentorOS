from fastapi.testclient import TestClient

import backend.app.admin.router as admin_routes
import backend.app.auth.router as auth_routes
import backend.app.main as main_module
from backend.app.auth.router import get_current_user
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.student import Student
from backend.app.models.user import User
from backend.app.scoring.router import recalculation_status


def create_user(db, name: str, role: str = "Admin", is_active: bool = True) -> User:
    user = User(
        email=f"{name.lower().replace(' ', '.')}@example.edu",
        hashed_password="test-password",
        full_name=name,
        role=role,
        is_active=is_active,
    )
    db.add(user)
    db.flush()
    return user


def authenticate_as(role: str, client, db) -> User:
    user = create_user(db, f"{role} User", role)
    app.dependency_overrides[get_current_user] = lambda: user
    return user


def test_admin_can_inspect_integrations_without_returning_secrets(client, db, monkeypatch):
    authenticate_as("Admin", client, db)
    monkeypatch.setattr(settings, "OAUTH_CLIENT_ID", "public-client-id")
    monkeypatch.setattr(settings, "OAUTH_CLIENT_SECRET", "oauth-secret-value")
    monkeypatch.setattr(settings, "LLM_API_KEY", "llm-secret-value")

    response = client.get("/api/v1/admin/integrations")

    assert response.status_code == 200
    data = response.json()
    assert data["oauth"]["configured"] is True
    assert data["llm"]["configured"] is True
    assert "oauth-secret-value" not in response.text
    assert "llm-secret-value" not in response.text
    assert "last_run_at" in data["cron"]
    assert "last_status" in data["cron"]


def test_integration_status_is_admin_only(client, db):
    authenticate_as("Mentor", client, db)

    responses = [
        client.get("/api/v1/admin/integrations"),
        client.post("/api/v1/admin/integrations/cron/run"),
        client.post("/api/v1/admin/integrations/llm/test"),
    ]

    assert all(response.status_code == 403 for response in responses)


def test_admin_can_run_cron_and_status_updates(client, db):
    authenticate_as("Admin", client, db)
    student_user = create_user(db, "Score Student", "Student")
    db.add(Student(
        user_id=student_user.id,
        usn="CSE001",
        department="CSE",
        semester=3,
        attendance_rate=90,
        cgpa=8,
    ))
    db.commit()

    response = client.post("/api/v1/admin/integrations/cron/run")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["processed_count"] == 1
    assert data["ran_at"] == recalculation_status["last_run_at"]
    assert recalculation_status["last_status"] == "success"
    assert recalculation_status["last_processed_count"] == 1


def test_llm_test_returns_clean_error_without_api_key(client, db, monkeypatch):
    authenticate_as("Admin", client, db)
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    response = client.post("/api/v1/admin/integrations/llm/test")

    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is False
    assert data["error"] == "LLM_API_KEY is not configured"
    assert data["latency_ms"] == 0


def test_llm_test_returns_clean_error_for_invalid_key(client, db, monkeypatch):
    authenticate_as("Admin", client, db)
    monkeypatch.setattr(settings, "LLM_API_KEY", "invalid-test-key")

    class FakeResponse:
        is_success = False
        status_code = 401

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(admin_routes.httpx, "AsyncClient", FakeAsyncClient)

    response = client.post("/api/v1/admin/integrations/llm/test")

    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["error"] == "Provider returned HTTP 401"


def test_oauth_login_reports_missing_configuration(client, monkeypatch):
    monkeypatch.setattr(settings, "OAUTH_CLIENT_ID", "")
    monkeypatch.setattr(settings, "OAUTH_CLIENT_SECRET", "")

    response = client.get("/api/v1/auth/oauth/login")

    assert response.status_code == 503
    assert response.json()["detail"] == "OAuth is not configured"


def test_oauth_callback_returns_token_that_authenticates_user(client, db, monkeypatch):
    user = create_user(db, "OAuth User")

    class FakeOAuthClient:
        async def authorize_access_token(self, request):
            return {"userinfo": {"email": user.email}}

    monkeypatch.setattr(auth_routes, "get_oauth_client", lambda: FakeOAuthClient())
    monkeypatch.setattr(settings, "OAUTH_CLIENT_ID", "configured-client")
    monkeypatch.setattr(settings, "OAUTH_CLIENT_SECRET", "configured-secret")

    callback_response = client.get("/api/v1/auth/oauth/callback")

    assert callback_response.status_code == 200
    token = callback_response.json()["access_token"]
    me_response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me_response.status_code == 200
    assert me_response.json()["email"] == user.email


def test_scheduler_uses_configured_interval(monkeypatch):
    monkeypatch.setattr(settings, "CRON_ENABLED", True)
    monkeypatch.setattr(settings, "CRON_INTERVAL_MINUTES", 1)

    with TestClient(app):
        job = app.state.cron_scheduler.get_job("score-recalculation")
        assert job is not None
        assert job.trigger.interval.total_seconds() == 60


def test_scheduled_job_closes_its_database_session(monkeypatch):
    class FakeSession:
        closed = False

        def close(self):
            self.closed = True

    session = FakeSession()
    monkeypatch.setattr(main_module, "SessionLocal", lambda: session)
    monkeypatch.setattr(main_module, "run_recalculation", lambda db: 0)

    main_module.run_scheduled_recalculation()

    assert session.closed is True


def test_scheduled_job_recalculates_and_updates_status(db, monkeypatch):
    student_user = create_user(db, "Scheduled Student", "Student")
    db.add(Student(
        user_id=student_user.id,
        usn="CSE002",
        department="CSE",
        semester=4,
        attendance_rate=85,
        cgpa=7,
    ))
    db.commit()
    monkeypatch.setattr(main_module, "SessionLocal", lambda: db)

    main_module.run_scheduled_recalculation()

    assert recalculation_status["last_status"] == "success"
    assert recalculation_status["last_processed_count"] == 1
    assert recalculation_status["last_run_at"] is not None