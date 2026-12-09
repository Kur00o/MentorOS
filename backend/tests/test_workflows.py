"""End-to-end API workflows across all three roles."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.app.models import (Department, LmsActivity, Meeting, Mentor,
                                PlacementProfile, RiskAlert, Student, StudentConsent,
                                StudentSuccessScore, User,)
from backend.app.integrations import connectors, llm
from backend.app.scoring import engine, formula, risk


def future(days=3, hour=11):
    d = datetime.now(timezone.utc) + timedelta(days=days)
    return d.replace(hour=hour, minute=0, second=0, microsecond=0).isoformat()


# ── seed integrity ─────────────────────────────────────────────────────────
def test_seed_is_complete_and_labelled(database, db):
    assert database["students"] == 150
    assert db.scalar(select(func.count(Student.id))) == 150
    assert db.scalar(select(func.count(Student.id)).where(
        Student.is_synthetic.is_(False))) == 0
    assert all(u.startswith("DEMO") for u in db.scalars(select(Student.usn)))
    assert db.scalar(select(func.count(User.id)).where(
        ~User.email.like("%@mentoros.demo"))) == 0
    for role in ("student", "mentor", "admin"):
        assert db.scalar(select(User).where(
            User.email == f"{role}@mentoros.demo")).role == role
    assert set(database["bands"]) >= {"green", "amber", "coral"}


def test_stored_scores_match_formula(db):
    """The mirrored score on every student equals a fresh computation."""
    live = engine.compute_scores(db)
    for st in db.scalars(select(Student)):
        assert st.success_score == live[st.id].total_score
        assert st.risk_category == live[st.id].risk_category


def test_allocation_rules_hold_in_seed(db):
    for m in db.scalars(select(Mentor)):
        mentees = db.scalars(select(Student).where(
            Student.mentor_id == m.id)).all()
        assert len(mentees) <= m.max_mentees
        assert all(s.department_id == m.department_id for s in mentees)


# ── student ────────────────────────────────────────────────────────────────
def test_student_overview_exposes_metrics_when_data_is_available(as_student):
    response = as_student.get("/api/v1/students/me")
    assert response.status_code == 200
    data = response.json()
    # Basic student and mentoring information remains available.
    assert data["mentor"]["name"]
    assert "meetings" in data
    # The seeded student has all four usable scoring pillars.
    for key in ("score", "attendance", "academics", "engagement", "placement", "history",):
        assert key in data
    assert data["score"]["total"] is not None
    # Risk insights have a separate availability gate.
    assert "alerts" not in data
    for meeting in data["meetings"]["past"]:
        assert "private_notes" not in (meeting["log"] or {})


def test_student_overview_hides_metrics_when_data_is_missing(student_without_institutional_data):
    response = student_without_institutional_data.get("/api/v1/students/me")

    assert response.status_code == 200
    data = response.json()

    assert "profile" in data
    assert "meetings" in data

    for key in (
        "score",
        "attendance",
        "academics",
        "engagement",
        "placement",
        "history",
        "alerts",
    ):
        assert key not in data


def test_student_overview_treats_zero_activity_and_empty_placement_as_available(
    student_without_institutional_data, db
):
    student = db.scalar(
        select(Student).where(
            Student.user_id == student_without_institutional_data.user.id
        )
    )

    db.add(
        LmsActivity(
            student_id=student.id,
            period="2026-ODD",
        )
    )
    db.add(
        PlacementProfile(
            student_id=student.id,
        )
    )
    db.commit()

    response = student_without_institutional_data.get("/api/v1/students/me")

    assert response.status_code == 200
    data = response.json()

    # Zero-valued LMS data is still available.
    assert "engagement" in data
    assert data["engagement"]["login_count"] == 0
    assert data["engagement"]["active_minutes"] == 0
    assert data["engagement"]["assignments_submitted"] == 0

    # An empty placement profile is still available.
    assert "placement" in data
    assert data["placement"]["has_resume"] is False
    assert data["placement"]["skills"] == []
    assert data["placement"]["certifications"] == []
    assert data["placement"]["internships"] == 0

    # Attendance and academics are still missing.
    assert "attendance" not in data
    assert "academics" not in data

    # The complete four-pillar score must remain unavailable.
    assert "score" not in data
    assert "history" not in data


def test_student_profile_update_validates(as_student):
    assert as_student.patch("/api/v1/students/me",
                            json={"phone": "call me maybe"}).status_code == 422
    r = as_student.patch(
        "/api/v1/students/me", json={"bio": "Hello", "interests": ["Robotics", " ", "Chess"]})
    assert r.status_code == 200 and r.json()["interests"] == [
        "Robotics", "Chess"]


def test_placement_update_is_available_when_institutional_data_exists(as_student):
    response = as_student.put(
        "/api/v1/students/me/placement",
        json={"skills": ["Python", "SQL", "React"]},
    )
    assert response.status_code == 200
    assert response.json()["placement"]["skills"] == ["Python", "SQL", "React"]


def test_student_can_create_first_placement_profile(student_without_institutional_data):
    response = student_without_institutional_data.put(
        "/api/v1/students/me/placement",
        json={"skills": ["Python", "SQL"]},
    )

    assert response.status_code == 200, response.text

    overview = student_without_institutional_data.get("/api/v1/students/me")
    assert overview.status_code == 200
    assert overview.json()["placement"]["skills"] == ["Python", "SQL"]


def test_what_if_simulation_is_available_when_all_pillars_exist(as_student):
    sid = as_student.get("/api/v1/auth/me").json()["student_id"]
    response = as_student.post(
        f"/api/v1/scoring/students/{sid}/simulate",
        json={"attendance": 95, "sgpa": 9},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["current"]["total_score"] is not None
    assert payload["simulated"]["total_score"] is not None


def test_consent_rules(as_student):
    sid = as_student.get("/api/v1/auth/me").json()["student_id"]
    r = as_student.patch(
        f"/api/v1/students/{sid}/consents", json={"category": "placement", "consented": False})
    assert r.status_code == 200 and r.json()["placement"]["consented"] is False
    assert as_student.patch(f"/api/v1/students/{sid}/consents", json={
                            "category": "wellness", "consented": True}).status_code == 403
    as_student.patch(f"/api/v1/students/{sid}/consents",
                     json={"category": "placement", "consented": True})


# ── meetings lifecycle ─────────────────────────────────────────────────────
def test_meeting_request_confirm_log_and_actions(as_student, as_mentor):
    r = as_student.post("/api/v1/mentoring/meetings", json={
                        "title": "Help with OS internals", "scheduled_at": future(4, 9), "mode": "video"})
    assert r.status_code == 201, r.text
    meeting = r.json()
    assert meeting["status"] == "requested"
    # mentor gets a notification
    assert any(n["kind"] == "meeting_request" for n in as_mentor.get(
        "/api/v1/notifications").json()["items"])
    # student cannot reschedule, only cancel
    assert as_student.patch(f"/api/v1/mentoring/meetings/{meeting['id']}", json={
                            "title": "Changed title"}).status_code == 403
    r = as_mentor.patch(
        f"/api/v1/mentoring/meetings/{meeting['id']}", json={"status": "scheduled"})
    assert r.status_code == 200 and r.json()["status"] == "scheduled"
    # cannot log a future meeting
    assert as_mentor.post(f"/api/v1/mentoring/meetings/{meeting['id']}/log", json={
                          "summary": "Too early to log this one"}).status_code == 400


def test_log_past_meeting_and_toggle_action(as_mentor, as_student, db):
    sid = as_student.get("/api/v1/auth/me").json()["student_id"]
    mentor_id = as_mentor.get("/api/v1/auth/me").json()["mentor_id"]
    m = Meeting(mentor_id=mentor_id, student_id=sid, title="Walk-in chat",
                scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2), status="scheduled")
    db.add(m)
    db.commit()
    body = {"summary": "Discussed the attendance dip and a recovery plan.", "topics": ["attendance"],
            "action_items": [{"text": "Attend all OS lectures this week"}], "student_mood": "stressed", "private_notes": "Seems tired"}
    r = as_mentor.post(f"/api/v1/mentoring/meetings/{m.id}/log", json=body)
    assert r.status_code == 201 and r.json()["status"] == "completed"
    assert as_mentor.post(
        f"/api/v1/mentoring/meetings/{m.id}/log", json=body).status_code == 409
    action_id = r.json()["log"]["action_items"][0]["id"]
    seen = as_student.get("/api/v1/mentoring/meetings").json()
    mine = next(x for x in seen if x["id"] == m.id)
    assert "private_notes" not in mine["log"]
    r = as_student.patch(
        f"/api/v1/mentoring/meetings/{m.id}/actions/{action_id}", json={"done": True})
    assert r.status_code == 200 and r.json()["action_items"][0]["done"] is True


def test_meeting_clash_detected(as_mentor):
    roster = as_mentor.get("/api/v1/students?page_size=50").json()["items"]
    t = future(9, 13)
    a = as_mentor.post("/api/v1/mentoring/meetings", json={
                       "student_id": roster[0]["id"], "title": "Slot A", "scheduled_at": t, "duration_minutes": 30})
    assert a.status_code == 201
    b = as_mentor.post("/api/v1/mentoring/meetings",
                       json={"student_id": roster[1]["id"], "title": "Slot B", "scheduled_at": t})
    assert b.status_code == 409


def test_mentor_cannot_schedule_with_non_mentee(as_mentor, db):
    mentor_id = as_mentor.get("/api/v1/auth/me").json()["mentor_id"]
    other = db.scalar(select(Student).where(Student.mentor_id != mentor_id))
    r = as_mentor.post("/api/v1/mentoring/meetings",
                       json={"student_id": other.id, "title": "Nope", "scheduled_at": future()})
    assert r.status_code == 404


def test_past_scheduling_rejected(as_mentor):
    roster = as_mentor.get("/api/v1/students").json()["items"]
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    assert as_mentor.post("/api/v1/mentoring/meetings", json={
                          "student_id": roster[0]["id"], "title": "Past", "scheduled_at": past}).status_code == 422


def test_mentor_dashboard(as_mentor):
    d = as_mentor.get("/api/v1/mentoring/dashboard").json()
    assert d["kpis"]["mentees"] == len(d["roster"]) > 0
    assert d["attention"] and all(a["band"] in (
        "amber", "coral") or a["high_alerts"] for a in d["attention"])


def test_mentor_alerts_are_available_when_risk_data_exists(as_mentor):
    response = as_mentor.get("/api/v1/alerts")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_allocation_overview_and_auto(as_admin):
    ov = as_admin.get("/api/v1/allocation/overview").json()
    assert ov["stats"]["unassigned"] > 0
    bands = [p["band"] for p in ov["pending"]]
    order = {"coral": 0, "amber": 1, "insufficient_data": 2, "green": 3}
    assert bands == sorted(bands, key=order.get)

    dry = as_admin.post("/api/v1/allocation/auto", json={"dry_run": True}).json()
    assert dry["dry_run"] and dry["allocated"] > 0

    real = as_admin.post("/api/v1/allocation/auto",
                         json={"dry_run": False}).json()
    assert real["allocated"] == dry["allocated"]

    after = as_admin.get("/api/v1/allocation/overview").json()
    assert after["stats"]["unassigned"] == ov["stats"]["unassigned"] - \
        real["allocated"]
    assert all(m["load"] <= m["capacity"] for m in after["mentors"])


def test_allocation_rules_enforced(as_admin, db, foreign_student):
    demo_dept = db.scalar(select(User.department_id).where(User.email == "student@mentoros.demo"))
    own_mentor = db.scalar(select(Mentor).where(
        Mentor.department_id == demo_dept, Mentor.max_mentees > 0))
    # cross-department → mismatch (admin can see both, still refused)
    r = as_admin.post("/api/v1/allocation/assign",
                      json={"student_id": foreign_student.id, "mentor_id": own_mentor.id})
    assert r.status_code == 400 and r.json(
    )["error"]["code"] == "department_mismatch"
    # capacity
    full = as_admin.patch(
        f"/api/v1/allocation/mentors/{own_mentor.id}", json={"max_mentees": 0})
    assert full.status_code == 400  # cannot drop below current load
    student = db.scalar(select(Student).where(
        Student.department_id == demo_dept, Student.mentor_id != own_mentor.id))
    load = db.scalar(select(func.count(Student.id)).where(
        Student.mentor_id == own_mentor.id))
    as_admin.patch(
        f"/api/v1/allocation/mentors/{own_mentor.id}", json={"max_mentees": load})
    r = as_admin.post("/api/v1/allocation/assign",
                      json={"student_id": student.id, "mentor_id": own_mentor.id})
    assert r.status_code == 400 and r.json(
    )["error"]["code"] == "capacity_reached"
    as_admin.patch(
        f"/api/v1/allocation/mentors/{own_mentor.id}", json={"max_mentees": load + 1})
    r = as_admin.post("/api/v1/allocation/assign", json={
                    "student_id": student.id, "mentor_id": own_mentor.id, "reason": "Better fit"})
    assert r.status_code == 200 and r.json()["reassigned"] is True
    hist = as_admin.get(
        f"/api/v1/allocation/history?student_id={student.id}").json()
    assert hist[0]["reason"] == "Better fit" and hist[0]["ended_at"] is None
    unassigned = as_admin.delete(f"/api/v1/allocation/students/{student.id}")
    assert unassigned.status_code == 200
    db.refresh(student)
    assert student.mentor_id is None
    assert as_admin.delete(f"/api/v1/allocation/students/{student.id}").status_code == 400


def test_admin_student_deletion_cascades_and_removes_auth(as_admin, as_mentor, db, monkeypatch):
    from backend.app.admin import router as admin_router

    department = db.scalar(select(Department).where(Department.code == "ECE"))
    suffix = uuid4().hex[:12]
    user = User(
        auth_user_id=f"auth-{suffix}",
        email=f"delete-student-{suffix}@example.edu",
        full_name="Student to delete",
        role="student",
        department_id=department.id,
    )
    db.add(user)
    db.flush()
    student = Student(
        user_id=user.id,
        usn=f"DELETE-{suffix}",
        full_name=user.full_name,
        department_id=department.id,
        semester=1,
    )
    db.add(student)
    db.flush()
    student_id = student.id
    user_id = user.id
    db.add(StudentConsent(student_id=student.id, category="academic"))
    db.commit()

    auth_deletions = []
    monkeypatch.setattr(admin_router.supabase_admin, "delete_auth_user", auth_deletions.append)

    denied = as_mentor.delete(f"/api/v1/admin/students/{student_id}")
    assert denied.status_code == 403

    response = as_admin.delete(f"/api/v1/admin/students/{student_id}")
    assert response.status_code == 200
    assert auth_deletions == [f"auth-{suffix}"]
    db.expire_all()
    assert db.get(Student, student_id) is None
    assert db.get(User, user_id) is None
    assert db.scalar(select(StudentConsent.id).where(StudentConsent.student_id == student_id)) is None


def test_student_delete_fails_closed_when_auth_admin_is_unavailable(as_admin, db):
    department = db.scalar(select(Department).where(Department.code == "ECE"))
    suffix = uuid4().hex[:12]
    user = User(
        auth_user_id=f"unavailable-{suffix}",
        email=f"auth-unavailable-{suffix}@example.edu",
        full_name="Student with Auth",
        role="student",
        department_id=department.id,
    )
    db.add(user)
    db.flush()
    user_id = user.id
    student = Student(
        user_id=user.id,
        usn=f"AUTH-{suffix}",
        full_name=user.full_name,
        department_id=department.id,
        semester=1,
    )
    db.add(student)
    db.commit()
    student_id = student.id

    response = as_admin.delete(f"/api/v1/admin/students/{student_id}")
    assert response.status_code == 503
    db.expire_all()
    assert db.get(Student, student_id) is not None
    db.delete(db.get(Student, student_id))
    db.delete(db.get(User, user_id))
    db.commit()


def test_admin_can_delete_student_without_login(as_admin, db):
    department = db.scalar(select(Department).where(Department.code == "ECE"))
    suffix = uuid4().hex[:12]
    student = Student(
        usn=f"NOLOGIN-{suffix}",
        full_name="Student without a login",
        department_id=department.id,
        semester=1,
    )
    db.add(student)
    db.commit()
    student_id = student.id

    response = as_admin.delete(f"/api/v1/admin/students/{student_id}")
    assert response.status_code == 200
    db.expire_all()
    assert db.get(Student, student_id) is None


# ── analytics ──────────────────────────────────────────────────────────────
def test_admin_department_analytics(as_admin):
    a = as_admin.get("/api/v1/analytics/department").json()
    assert a["kpis"]["students"] == sum(a["bands"].values())
    assert a["trend"] and a["semesters"] and a["subjects"] and a["mentors"] and a["placement"]["funnel"]


def test_admin_institution(as_admin):
    a = as_admin.get("/api/v1/analytics/institution").json()
    assert len(a["departments"]) == 3 and sum(d["students"]
                                              for d in a["departments"]) == 150
    assert any(b["kind"] == "synthetic" for b in a["batches"])
    assert any(i["key"] == "database" for i in a["integrations"])


# ── imports / exports ──────────────────────────────────────────────────────
def test_attendance_import_with_row_errors(as_admin, db):
    st = db.scalar(select(Student).where(Student.semester == 5))
    from backend.app.models import Subject
    sub = db.scalar(select(Subject).where(
        Subject.department_id == st.department_id, Subject.semester == 5))
    csv = ("usn,subject_code,total_classes,attended_classes\n"
           f"{st.usn},{sub.code},60,55\n"
           f"{st.usn},{sub.code},10,12\n"
           f"NOPE123,{sub.code},10,5\n"
           f"{st.usn},XX999,10,5\n")
    r = as_admin.post("/api/v1/admin/imports/attendance",
                      files={"file": ("att.csv", csv, "text/csv")})
    data = r.json()
    assert r.status_code == 200 and data["row_count"] == 4 and data[
        "success_count"] == 1 and data["status"] == "partial"
    reasons = {e["column"] for e in data["error_log"]}
    assert {"attended_classes", "usn", "subject_code"} <= reasons
    assert data["recomputed"] == 1


def test_import_rejects_bad_file(as_admin):
    r = as_admin.post("/api/v1/admin/imports/lms",
                      files={"file": ("x.csv", b"\xff\xfe\x00bad", "text/csv")})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_file"


def test_imports_require_admin(as_mentor, foreign_student):
    csv = f"usn,sgpa,semester\n{foreign_student.usn},8.1,3\n"
    r = as_mentor.post("/api/v1/admin/imports/results",
                       files={"file": ("r.csv", csv, "text/csv")})
    assert r.status_code == 403


def test_naac_export_respects_consent(as_admin, as_student, db):
    sid = as_student.get("/api/v1/auth/me").json()["student_id"]
    as_student.patch(f"/api/v1/students/{sid}/consents",
                     json={"category": "attendance", "consented": False})
    r = as_admin.get("/api/v1/admin/exports/naac")
    assert r.status_code == 200 and r.headers["content-type"].startswith(
        "text/csv")
    usn = db.get(Student, sid).usn
    line = next(l for l in r.text.splitlines() if l.startswith(usn))
    assert "Consent not given" in line and line.endswith("synthetic")
    as_student.patch(f"/api/v1/students/{sid}/consents",
                     json={"category": "attendance", "consented": True})


def test_templates_and_audit(as_admin):
    t = as_admin.get("/api/v1/admin/imports/templates/attendance")
    assert t.status_code == 200 and t.text.startswith("usn,subject_code")
    log = as_admin.get("/api/v1/admin/audit-log").json()
    assert any(e["action"] == "export_naac" for e in log)


# ── admin users ────────────────────────────────────────────────────────────
def test_admin_user_lifecycle(as_admin, db):
    dept = db.scalar(select(Department).where(Department.code == "ECE"))
    r = as_admin.post("/api/v1/admin/users", json={"email": "new.mentor@example.edu", "full_name": "New Mentor", "role": "mentor",
                                                   "department_id": dept.id, "provision_login": False})
    assert r.status_code == 201
    uid = r.json()["user"]["id"]
    assert as_admin.post("/api/v1/admin/users", json={"email": "new.mentor@example.edu", "full_name": "Dup", "role": "mentor",
                                                      "department_id": dept.id, "provision_login": False}).status_code == 409
    assert db.scalar(select(Mentor).where(Mentor.user_id == uid)) is not None
    r = as_admin.patch(f"/api/v1/admin/users/{uid}", json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    # Provisioning without Supabase configured fails loudly, not silently.
    assert as_admin.post(
        f"/api/v1/admin/users/{uid}/provision", json={}).status_code == 503


@pytest.fixture
def fake_auth(monkeypatch):
    """Stand-in for the Supabase Auth admin API: records what would be sent."""
    from backend.app.admin import router as admin_router
    calls = []

    def create_or_update(email, password, *, full_name, role, must_change_password=None):
        calls.append({"email": email, "password": password, "role": role, "must_change": must_change_password})
        return {"id": f"auth-{email}"}

    monkeypatch.setattr(admin_router.supabase_admin, "create_or_update_auth_user", create_or_update)
    monkeypatch.setattr(admin_router.supabase_admin, "send_password_recovery", lambda email, redirect_to=None: None)
    return calls


@pytest.fixture
def role_defaults(monkeypatch):
    from backend.app.core.config import settings
    monkeypatch.setattr(settings, "DEFAULT_PASSWORD_STUDENT", "student-default-pw")
    monkeypatch.setattr(settings, "DEFAULT_PASSWORD_MENTOR", "mentor-default-pw")
    monkeypatch.setattr(settings, "DEFAULT_PASSWORD_ADMIN", "")


def _new_mentor(as_admin, db, email):
    dept = db.scalar(select(Department).where(Department.code == "ECE"))
    r = as_admin.post("/api/v1/admin/users", json={"email": email, "full_name": "Pw Mentor", "role": "mentor",
                                                   "department_id": dept.id, "provision_login": False})
    assert r.status_code == 201
    return r.json()["user"]["id"]


def test_admin_chosen_password_is_never_echoed_and_forces_a_change(as_admin, db, fake_auth):
    uid = _new_mentor(as_admin, db, "pw.mentor@example.edu")
    assert as_admin.post(f"/api/v1/admin/users/{uid}/provision", json={"password": "short"}).status_code == 422
    assert fake_auth == []
    r = as_admin.post(f"/api/v1/admin/users/{uid}/provision", json={"password": "a-chosen-password", "send_reset_email": True})
    assert r.status_code == 200
    assert r.json()["temporary_password"] is None and r.json()["password_kind"] == "chosen"
    assert fake_auth[-1] == {"email": "pw.mentor@example.edu", "password": "a-chosen-password", "role": "mentor", "must_change": True}
    entry = next(e for e in as_admin.get("/api/v1/admin/audit-log").json() if e["action"] == "user_provision_login")
    assert entry["details"] == {"password": "chosen", "reset_email": True}


def test_reset_password_to_role_default(as_admin, db, fake_auth, role_defaults):
    assert as_admin.get("/api/v1/admin/password-defaults").json() == {"student": True, "mentor": True, "admin": False}
    uid = _new_mentor(as_admin, db, "reset.mentor@example.edu")
    r = as_admin.post(f"/api/v1/admin/users/{uid}/password/reset-default")
    assert r.status_code == 200 and r.json()["password_kind"] == "default" and r.json()["user"]["has_login"]
    assert fake_auth[-1] == {"email": "reset.mentor@example.edu", "password": "mentor-default-pw", "role": "mentor", "must_change": True}
    log = as_admin.get("/api/v1/admin/audit-log").json()
    entry = next(e for e in log if e["action"] == "user_password_reset_default")
    assert entry["details"] == {"role": "mentor"} and "mentor-default-pw" not in str(log)  # the value is never logged
    # own account, demo accounts and roles without a default are refused
    me = as_admin.get("/api/v1/auth/me").json()
    assert as_admin.post(f"/api/v1/admin/users/{me['id']}/password/reset-default").status_code == 403
    demo = db.scalar(select(User).where(User.is_synthetic.is_(True), User.role == "student"))
    assert as_admin.post(f"/api/v1/admin/users/{demo.id}/password/reset-default").status_code == 403
    admin2 = as_admin.post("/api/v1/admin/users", json={"email": "second.admin@example.edu", "full_name": "Second Admin",
                                                        "role": "admin", "provision_login": False}).json()["user"]["id"]
    r = as_admin.post(f"/api/v1/admin/users/{admin2}/password/reset-default")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_configured"
    assert as_admin.post("/api/v1/admin/users/999999/password/reset-default").status_code == 404


def test_new_account_gets_role_default_password(as_admin, db, fake_auth, role_defaults):
    dept = db.scalar(select(Department).where(Department.code == "ECE"))
    r = as_admin.post("/api/v1/admin/users", json={"email": "fresh.mentor@example.edu", "full_name": "Fresh Mentor",
                                                   "role": "mentor", "department_id": dept.id})
    assert r.status_code == 201
    assert r.json()["password_kind"] == "default" and r.json()["temporary_password"] is None
    assert fake_auth[-1]["password"] == "mentor-default-pw" and fake_auth[-1]["must_change"] is True
    # no default for admins: a random temporary password is generated and shown once
    r = as_admin.post("/api/v1/admin/users", json={"email": "fresh.admin@example.edu", "full_name": "Fresh Admin", "role": "admin"})
    assert r.json()["password_kind"] == "temporary" and r.json()["temporary_password"] == fake_auth[-1]["password"]


def test_non_admins_cannot_reset_passwords(as_mentor, as_student):
    for c in (as_mentor, as_student):
        assert c.post("/api/v1/admin/users/1/password/reset-default").status_code == 403
        assert c.get("/api/v1/admin/password-defaults").status_code == 403


@pytest.fixture
def fake_create(monkeypatch):
    """Stand-in for creating a Supabase Auth identity on first sign-in."""
    from backend.app.core import auth_router
    state = {"calls": [], "existing": set()}

    def create(email, password, *, full_name, role, must_change_password):
        if email in state["existing"]:
            raise auth_router.supabase_admin.AuthUserExists(422, "exists")
        state["calls"].append({"email": email, "password": password, "role": role, "must_change": must_change_password})
        return {"id": f"auth-{email}"}

    monkeypatch.setattr(auth_router.supabase_admin, "create_auth_user", create)
    return state


def _first(client, email, password):
    return client.post("/api/v1/auth/first-sign-in", json={"email": email, "password": password})


def test_first_sign_in_with_role_default_creates_the_login(client, as_admin, db, fake_create, role_defaults):
    uid = _new_mentor(as_admin, db, "First.Mentor@example.edu")
    r = _first(client, "  first.mentor@EXAMPLE.edu ", "mentor-default-pw")
    assert r.status_code == 200
    assert fake_create["calls"] == [{"email": "first.mentor@example.edu", "password": "mentor-default-pw", "role": "mentor", "must_change": True}]
    assert db.get(User, uid).auth_user_id == "auth-first.mentor@example.edu"
    # once a login exists, the default no longer creates or changes anything
    assert _first(client, "first.mentor@example.edu", "mentor-default-pw").status_code == 401
    assert len(fake_create["calls"]) == 1


def test_first_sign_in_refusals_all_look_like_a_wrong_password(client, as_admin, db, fake_create, role_defaults, monkeypatch):
    from backend.app.core.config import settings
    _new_mentor(as_admin, db, "other.mentor@example.edu")
    inactive = _new_mentor(as_admin, db, "gone.mentor@example.edu")
    as_admin.patch(f"/api/v1/admin/users/{inactive}", json={"is_active": False})
    _new_mentor(as_admin, db, "had.login@example.edu")
    fake_create["existing"].add("had.login@example.edu")
    admin2 = as_admin.post("/api/v1/admin/users", json={"email": "noadmin.default@example.edu", "full_name": "No Default",
                                                        "role": "admin", "provision_login": False})
    assert admin2.status_code == 201
    demo = db.scalar(select(User).where(User.is_synthetic.is_(True), User.role == "student"))
    cases = [
        ("other.mentor@example.edu", "wrong-password"),        # not the default
        ("other.mentor@example.edu", "student-default-pw"),    # another role's default
        ("nobody@example.edu", "mentor-default-pw"),           # no such profile
        ("gone.mentor@example.edu", "mentor-default-pw"),      # deactivated
        ("had.login@example.edu", "mentor-default-pw"),        # a login already exists in Supabase: never overwritten
        ("noadmin.default@example.edu", ""),                   # role without a default
        (demo.email, "student-default-pw"),                    # demo account
    ]
    for email, pw in cases:
        r = _first(client, email, pw or "x")
        assert r.status_code in (401, 422), (email, r.status_code)
        if r.status_code == 401:
            assert r.json()["error"]["code"] == "invalid_credentials", email
    monkeypatch.setattr(settings, "ALLOWED_EMAIL_DOMAINS", ["college.test"])
    assert _first(client, "other.mentor@example.edu", "mentor-default-pw").status_code == 401  # outside allowed domains
    assert fake_create["calls"] == []


def test_admin_cannot_demote_self(as_admin):
    me = as_admin.get("/api/v1/auth/me").json()
    assert as_admin.patch(
        f"/api/v1/admin/users/{me['id']}", json={"role": "mentor"}).status_code == 403


def test_synthetic_admin_cannot_purge(as_admin):
    r = as_admin.post("/api/v1/admin/batches/purge-synthetic",
                      json={"confirm": "PURGE SYNTHETIC DATA"})
    assert r.status_code == 403


def test_purge_requires_confirmation_phrase(as_admin):
    r = as_admin.post("/api/v1/admin/batches/purge-synthetic",
                      json={"confirm": "yes"})
    assert r.status_code == 400


def test_integrations_listing(as_admin):
    data = as_admin.get("/api/v1/admin/integrations").json()
    keys = {i["key"] for i in data["integrations"]}
    assert {"database", "supabase_auth", "llm", "email",
            "erp", "lms", "attendance", "placement"} <= keys
    r = as_admin.post("/api/v1/admin/integrations/erp/sync",
                      data={"dataset": "students"})
    assert r.status_code == 409 and r.json(
    )["error"]["code"] == "not_configured"


# ── companion ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("who,question,intent", [
    ("as_student", "How am I doing?", "score"),
    ("as_student", "How many classes can I skip?", "attendance"),
    ("as_student", "What should I focus on to improve?", "improve"),
    ("as_student", "What if my SGPA was 9?", "whatif"),
    ("as_mentor", "Who needs attention?", "attention"),
    ("as_admin", "Which mentor is overloaded?", "workload"),
    ("as_admin", "Give me a department summary", "department"),
    ("as_admin", "System status", "system"),
])
def test_companion_grounded_answers(request, monkeypatch, who, question, intent):
    # These tests exercise the deterministic grounded fallback with an
    # institution that has configured an LLM provider.
    monkeypatch.setattr(llm, "get_provider", lambda: type(
        "ConfiguredProvider", (), {"name": "test", "model": "test"})())
    monkeypatch.setattr(llm, "complete", lambda system, messages: None)
    actor = request.getfixturevalue(who)
    r = actor.post("/api/v1/companion/chat", json={"message": question})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["intent"] == intent and len(
        data["answer"]) > 40 and data["provider"] == "grounded"


def test_companion_policy_question_uses_knowledge(as_student, monkeypatch):
    monkeypatch.setattr(llm, "get_provider", lambda: type(
        "ConfiguredProvider", (), {"name": "test", "model": "test"})())
    monkeypatch.setattr(llm, "complete", lambda system, messages: None)
    data = as_student.post("/api/v1/companion/chat",
                           json={"message": "How is the success score calculated?"}).json()
    assert data["sources"] and "35%" in data["answer"]


def test_companion_respects_scope(as_mentor, foreign_student, db, monkeypatch):
    monkeypatch.setattr(llm, "get_provider", lambda: type(
        "ConfiguredProvider", (), {"name": "test", "model": "test"})())
    monkeypatch.setattr(llm, "complete", lambda system, messages: None)
    name = db.get(User, foreign_student.user_id).full_name
    data = as_mentor.post("/api/v1/companion/chat",
                          json={"message": f"Brief me on {foreign_student.usn}"}).json()
    assert name not in data["answer"]


def test_companion_history(as_student, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(llm, "get_provider", lambda: type(
        "ConfiguredProvider", (), {"name": "test", "model": "test"},)(),)
    monkeypatch.setattr(llm, "complete", lambda system, messages: SimpleNamespace(
        text="This is a test response.", provider="test", model="test",),)
    response = as_student.post(
        "/api/v1/companion/chat", json={"message": "How is the success score calculated?"},)
    assert response.status_code == 200
    history = as_student.get("/api/v1/companion/history").json()
    assert history["messages"]
    assert history["messages"][0]["role"] == "user"
    assert history["messages"][-1]["role"] == "assistant"


# ── cron ───────────────────────────────────────────────────────────────────
def test_nightly_cron_recomputes(client, db):
    before = db.scalar(select(func.count(StudentSuccessScore.id)))
    r = client.get("/api/v1/ops/cron/nightly",
                   headers={"Authorization": "Bearer test-cron"})
    assert r.status_code == 200 and r.json()["count"] == 150
    assert db.scalar(
        select(func.count(StudentSuccessScore.id))) == before + 150
    assert db.scalar(select(func.count(RiskAlert.id)).where(
        RiskAlert.status == "open")) > 0


def test_insufficient_data_does_not_auto_resolve_meeting_alert(db):
    student = db.scalar(
        select(Student).where(Student.mentor_id.is_not(None)).limit(1)
    )
    assert student is not None

    student.risk_category = "insufficient_data"

    alert = RiskAlert(
        student_id=student.id,
        rule="no_recent_meeting",
        severity="medium",
        title="At-risk student without a recent mentor meeting",
        detail="Existing alert must remain open without evaluable data.",
    )
    db.add(alert)
    db.flush()

    risk.detect_for_students(
        db,
        [student.id],
        period="2026-ODD",
    )

    db.refresh(alert)
    assert alert.status == "open"

    db.rollback()
