"""Admin upload API for mentor-allocation sheets (runs last: it writes to the
shared test database). Synthetic data only."""
from __future__ import annotations

import json

from sqlalchemy import select

from backend.app.models import Allocation, ImportJob, Mentor, Student, User

HEADER = "PRN,Name of Student,Div,Mentor Name,Mentor Email\n"
ROWS = (
    "1032259901,Test Student One,A,Prof. Zed Mentor,zed.mentor@example.test\n"
    "1032259902,Test Student Two,A,Zed Mentor,\n"
    "1032259903,Test Student Three,B,Zedd Mentor,\n"
    ",No Prn Here,B,Zed Mentor,\n"
)


def _files(text: str = HEADER + ROWS, name: str = "new_layout.csv"):
    return [("files", (name, text.encode(), "text/csv"))]


def test_unknown_layout_needs_branch_and_cohort(as_admin):
    r = as_admin.post("/api/v1/admin/allocation-import/preview", files=_files(), data={"alumni": "skip"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "needs_branch_cohort"


def test_preview_detects_columns_and_writes_nothing(as_admin, db):
    r = as_admin.post("/api/v1/admin/allocation-import/preview", files=_files(), data={"branch": "CSE", "cohort": "2025-26"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dry_run"] and body["stats"]["students"] == 3 and body["stats"]["allocations"] == 2
    assert body["detection"][0]["columns"]["prn"] == ["prn"]
    assert body["error_reasons"] == {"missing_or_invalid_prn": 1, "mentor_unresolved": 1}
    assert [m["spelling"] for m in body["unmatched_mentors"]] == ["Zedd Mentor"]
    assert body["unmatched_mentors"][0]["suggested_email"] == "zed.mentor@example.test"
    assert "reason" in body["errors_csv"].splitlines()[0]
    assert db.scalar(select(Student).where(Student.usn == "1032259901")) is None


def test_only_admin_can_import(as_mentor):
    r = as_mentor.post("/api/v1/admin/allocation-import/preview", files=_files(), data={"branch": "ECE", "cohort": "2025-26"})
    assert r.status_code == 403


def test_commit_with_approval_then_reimport_is_stable(as_admin, db):
    data = {"branch": "CSE", "cohort": "2025-26", "approvals": json.dumps({"Zedd Mentor": "zed.mentor@example.test"})}
    r = as_admin.post("/api/v1/admin/allocation-import/commit", files=_files(), data=data)
    assert r.status_code == 200, r.text
    body = r.json()
    assert not body["dry_run"] and body["load"]["students_created"] == 3 and body["load"]["aliases_saved"] == 1
    db.expire_all()
    mentor_user = db.scalar(select(User).where(User.email == "zed.mentor@example.test"))
    assert mentor_user.role == "mentor"
    three = db.scalar(select(Student).where(Student.usn == "1032259903"))
    assert three.mentor_id == mentor_user.mentor_profile.id and three.user_id is None
    job = db.get(ImportJob, body["load"]["import_job_id"])
    assert job.kind == "mentor_allocation" and "No Prn" not in json.dumps(job.error_log)  # no personal data in the log

    again = as_admin.post("/api/v1/admin/allocation-import/commit", files=_files(), data={"branch": "CSE", "cohort": "2025-26"})
    assert again.status_code == 200 and again.json()["load"]["students_created"] == 0
    assert again.json()["stats"]["mentor_by_approved_alias"] == 1  # the stored alias needs no second approval
    db.expire_all()
    assert len(db.scalars(select(Allocation).where(Allocation.student_id == three.id)).all()) == 1

    roster = as_admin.get("/api/v1/students?q=test student three")
    assert roster.status_code == 200 and roster.json()["items"][0]["name"] == "Test Student Three"
    assert roster.json()["items"][0]["has_login"] is False
    profile = as_admin.get(f"/api/v1/students/{three.id}")
    assert profile.status_code == 200 and profile.json()["profile"]["cohort_year"] == "2025-26"


def test_alias_endpoints(as_admin, db):
    mentor = db.scalar(select(Mentor).join(User).where(User.email == "zed.mentor@example.test"))
    r = as_admin.post("/api/v1/admin/mentor-aliases", json={"spelling": "Prof. Z. Mentor", "mentor_id": mentor.id})
    assert r.status_code == 201 and r.json()["alias"] == "z mentor"
    listed = as_admin.get("/api/v1/admin/mentor-aliases").json()
    assert {"zedd mentor", "z mentor"} <= {a["alias"] for a in listed}
    assert as_admin.delete(f"/api/v1/admin/mentor-aliases/{r.json()['id']}").status_code == 204
