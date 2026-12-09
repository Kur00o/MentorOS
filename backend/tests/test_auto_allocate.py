import pytest

from backend.app.auth.router import get_current_user
from backend.app.main import app
from backend.app.models.mentor import Mentor
from backend.app.models.student import Student
from backend.app.models.user import User


def create_user(db, name: str, role: str) -> User:
    user = User(
        email=f"{name.lower().replace(' ', '.')}@example.edu",
        hashed_password="test-password",
        full_name=name,
        role=role,
    )
    db.add(user)
    db.flush()
    return user


def create_mentor(db, name: str, capacity: int, department: str = "CSE") -> Mentor:
    user = create_user(db, name, "Mentor")
    mentor = Mentor(user_id=user.id, department=department, max_mentees=capacity)
    db.add(mentor)
    db.flush()
    return mentor


def create_student(
    db,
    usn: str,
    mentor_id: int | None = None,
    department: str = "CSE",
) -> Student:
    user = create_user(db, usn, "Student")
    student = Student(
        user_id=user.id,
        usn=usn,
        department=department,
        semester=3,
        mentor_id=mentor_id,
    )
    db.add(student)
    db.flush()
    return student


def authenticate_as(role: str, client, db) -> User:
    user = create_user(db, f"{role} User", role)
    app.dependency_overrides[get_current_user] = lambda: user
    return user


def test_auto_allocate_dry_run_is_balanced_and_does_not_change_database(client, db):
    admin = authenticate_as("Admin", client, db)
    mentors = [create_mentor(db, f"Mentor {index}", 10) for index in range(2)]
    students = [create_student(db, f"CSE{index:03}") for index in range(5)]
    db.commit()

    response = client.post("/api/v1/mentoring/auto-allocate", json={"dry_run": True})

    assert response.status_code == 200
    data = response.json()
    assert data["dry_run"] is True
    assert data["assigned_count"] == 5
    assert data["skipped_count"] == 0
    loads = [sum(a["mentor_id"] == mentor.id for a in data["assignments"]) for mentor in mentors]
    assert max(loads) - min(loads) <= 1
    assert all(student.mentor_id is None for student in students)
    assert admin.role == "Admin"


def test_auto_allocate_live_respects_capacity_and_reports_skipped_students(client, db):
    authenticate_as("Admin", client, db)
    mentors = [create_mentor(db, f"Mentor {index}", 2) for index in range(2)]
    students = [create_student(db, f"CSE{index:03}") for index in range(5)]
    out_of_scope = create_student(db, "ECE000", department="ECE")
    db.commit()

    response = client.post(
        "/api/v1/mentoring/auto-allocate",
        json={"department": "CSE", "dry_run": False},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["assigned_count"] == 4
    assert data["skipped_count"] == 1
    assert data["warnings"]
    db.refresh(mentors[0])
    db.refresh(mentors[1])
    loads = [db.query(Student).filter(Student.mentor_id == mentor.id).count() for mentor in mentors]
    assert loads == [2, 2]
    assert sum(student.mentor_id is not None for student in students) == 4
    assert out_of_scope.mentor_id is None
    assert all(load <= mentor.max_mentees for load, mentor in zip(loads, mentors))


@pytest.mark.parametrize("role", ["Mentor", "Student"])
def test_auto_allocate_rejects_non_admin_users(client, db, role):
    authenticate_as(role, client, db)

    response = client.post("/api/v1/mentoring/auto-allocate", json={"dry_run": True})

    assert response.status_code == 403


def test_auto_allocate_warns_when_all_mentors_are_at_capacity(client, db):
    authenticate_as("Admin", client, db)
    mentor = create_mentor(db, "Full Mentor", 1)
    create_student(db, "CSE000", mentor_id=mentor.id)
    create_student(db, "CSE001")
    db.commit()

    response = client.post("/api/v1/mentoring/auto-allocate", json={"dry_run": False})

    assert response.status_code == 200
    data = response.json()
    assert data["assigned_count"] == 0
    assert data["skipped_count"] == 1
    assert data["warnings"] == ["No available mentor capacity in CSE."]


def test_deleted_allocation_is_the_only_student_reallocated(client, db):
    authenticate_as("Admin", client, db)
    first_mentor = create_mentor(db, "First Mentor", 5)
    second_mentor = create_mentor(db, "Second Mentor", 5)
    student = create_student(db, "CSE000", mentor_id=first_mentor.id)
    db.commit()

    delete_response = client.delete(f"/api/v1/mentoring/allocate/{student.id}")
    allocation_response = client.post("/api/v1/mentoring/auto-allocate", json={"dry_run": False})

    assert delete_response.status_code == 200
    assert allocation_response.status_code == 200
    data = allocation_response.json()
    assert data["assigned_count"] == 1
    assert [item["student_id"] for item in data["assignments"]] == [student.id]
    db.refresh(student)
    assert student.mentor_id in {first_mentor.id, second_mentor.id}


def test_transfer_and_unassign_actions_are_admin_actions(client, db):
    authenticate_as("Admin", client, db)
    first_mentor = create_mentor(db, "Transfer Source", 5)
    second_mentor = create_mentor(db, "Transfer Target", 5)
    student = create_student(db, "CSE100", mentor_id=first_mentor.id)
    db.commit()

    transfer = client.post(
        f"/api/v1/mentoring/transfer/{student.id}",
        json={"student_id": student.id, "mentor_id": second_mentor.id},
    )
    unassign = client.delete(f"/api/v1/mentoring/allocate/{student.id}")

    assert transfer.status_code == 200
    assert unassign.status_code == 200
    db.refresh(student)
    assert student.mentor_id is None


def test_delete_student_removes_student_user_and_meetings(client, db):
    authenticate_as("Admin", client, db)
    mentor = create_mentor(db, "Deletion Mentor", 5)
    student = create_student(db, "CSE200", mentor_id=mentor.id)
    db.commit()

    from backend.app.models.meeting import Meeting
    from datetime import datetime
    db.add(Meeting(
        mentor_id=mentor.id,
        student_id=student.id,
        title="Test meeting",
        date=datetime.utcnow(),
    ))
    db.commit()
    student_id = student.id
    user_id = student.user_id

    response = client.delete(f"/api/v1/students/{student_id}")

    assert response.status_code == 200
    assert db.query(Student).filter(Student.id == student_id).first() is None
    assert db.query(User).filter(User.id == user_id).first() is None
    assert db.query(Meeting).filter(Meeting.student_id == student_id).count() == 0


def test_delete_student_is_admin_only(client, db):
    authenticate_as("Student", client, db)
    student = create_student(db, "CSE201")
    db.commit()

    response = client.delete(f"/api/v1/students/{student.id}")

    assert response.status_code == 403