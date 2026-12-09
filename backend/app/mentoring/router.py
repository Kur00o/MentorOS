import heapq
from typing import Any, List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from backend.app.core.database import get_db
from backend.app.auth.router import get_current_user
from backend.app.models.user import User
from backend.app.models.student import Student
from backend.app.models.mentor import Mentor
from backend.app.models.meeting import Meeting
from backend.app.mentoring import schemas as mentoring_schemas
from backend.app.students import schemas as student_schemas

router = APIRouter()


@router.get("/mentors")
def list_mentors(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Any:
    """List mentors with allocation capacity (HOD or Admin only)."""
    if current_user.role not in ["HOD", "Admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only HOD or Admin can view mentor allocation data",
        )

    mentors = db.query(Mentor).all()
    return [
        {
            "id": mentor.id,
            "name": mentor.user.full_name,
            "email": mentor.user.email,
            "department": mentor.department,
            "max_mentees": mentor.max_mentees,
            "current_mentees": db.query(Student).filter(Student.mentor_id == mentor.id).count(),
        }
        for mentor in mentors
    ]


@router.get("/roster", response_model=List[student_schemas.StudentResponse])
def get_mentor_roster(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
) -> Any:
    """
    Get list of students assigned to the current mentor.
    """
    if current_user.role != "Mentor":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only mentors can access their roster"
        )
    
    mentor = db.query(Mentor).filter(Mentor.user_id == current_user.id).first()
    if not mentor:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mentor profile not found"
        )
        
    return mentor.students


@router.post("/meetings", response_model=mentoring_schemas.MeetingResponse)
def schedule_meeting(
    meeting_in: mentoring_schemas.MeetingCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
) -> Any:
    """
    Schedule a meeting between a mentor and student.
    """
    if current_user.role != "Mentor":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only mentors can schedule meetings"
        )
        
    mentor = db.query(Mentor).filter(Mentor.user_id == current_user.id).first()
    if not mentor:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mentor profile not found"
        )
        
    # Verify student is in roster,
    student = db.query(Student).filter(Student.id == meeting_in.student_id).first()
    if not student or student.mentor_id != mentor.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Student is not assigned to this mentor"
        )
        
    db_meeting = Meeting(
        mentor_id=mentor.id,
        student_id=meeting_in.student_id,
        title=meeting_in.title,
        date=meeting_in.date,
        notes=meeting_in.notes,
        status="Scheduled"
    )
    db.add(db_meeting)
    db.commit()
    db.refresh(db_meeting)
    return db_meeting


@router.put("/meetings/{meeting_id}", response_model=mentoring_schemas.MeetingResponse)
def update_meeting(
    meeting_id: int,
    meeting_in: mentoring_schemas.MeetingUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
) -> Any:
    """
    Update meeting details (e.g. log notes and complete meeting).
    """
    meeting = db.query(Meeting).filter(Meeting.id == meeting_id).first()
    if not meeting:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Meeting not found"
        )
        
    # Authorization check
    mentor = db.query(Mentor).filter(Mentor.user_id == current_user.id).first()
    if not mentor or meeting.mentor_id != mentor.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have access to modify this meeting"
        )
        
    for field, value in meeting_in.model_dump(exclude_unset=True).items():
        setattr(meeting, field, value)
        
    db.commit()
    db.refresh(meeting)
    return meeting


@router.post("/allocate", status_code=status.HTTP_200_OK)
def allocate_student(
    allocation: mentoring_schemas.AllocationRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
) -> Any:
    """
    Allocate a student to a mentor (HOD or Admin only).
    """
    if current_user.role not in ["HOD", "Admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only HOD or Admin can allocate students to mentors"
        )
        
    student = db.query(Student).filter(Student.id == allocation.student_id).first()
    if not student:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Student not found"
        )
        
    mentor = db.query(Mentor).filter(Mentor.id == allocation.mentor_id).first()
    if not mentor:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mentor not found"
        )

    if student.department != mentor.department:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Department mismatch: {student.department} vs {mentor.department}"
        )

    if student.mentor_id != mentor.id:
        current_count = db.query(Student).filter(Student.mentor_id == mentor.id).count()
        if current_count >= mentor.max_mentees:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Mentor {mentor.user.full_name} is at max capacity ({mentor.max_mentees})"
            )
        
    student.mentor_id = mentor.id
    db.commit()
    return {"message": f"Successfully allocated Student {student.usn} to Mentor {mentor.user.full_name}"}


@router.post("/transfer/{student_id}", status_code=status.HTTP_200_OK)
def transfer_student(
    student_id: int,
    allocation: mentoring_schemas.AllocationRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Any:
    """Transfer a student's mentor assignment (Admin only)."""
    if current_user.role != "Admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admins can transfer student assignments",
        )
    if allocation.student_id != student_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Student ID mismatch")

    student = db.query(Student).filter(Student.id == student_id).first()
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found")
    mentor = db.query(Mentor).filter(Mentor.id == allocation.mentor_id).first()
    if not mentor:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Mentor not found")
    if student.department != mentor.department:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Department mismatch: {student.department} vs {mentor.department}",
        )
    if student.mentor_id != mentor.id:
        current_count = db.query(Student).filter(Student.mentor_id == mentor.id).count()
        if current_count >= mentor.max_mentees:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Mentor {mentor.user.full_name} is at max capacity ({mentor.max_mentees})",
            )

    student.mentor_id = mentor.id
    db.commit()
    return {"message": f"Successfully transferred Student {student.usn} to Mentor {mentor.user.full_name}"}


@router.delete("/allocate/{student_id}", status_code=status.HTTP_200_OK)
def delete_allocation(
    student_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Any:
    """Remove a student's mentor assignment (Admin only)."""
    if current_user.role != "Admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admins can delete allocations"
        )

    student = db.query(Student).filter(Student.id == student_id).first()
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found")
    if student.mentor_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Student is not currently allocated to any mentor"
        )

    student.mentor_id = None
    db.commit()
    return {"message": f"Deleted allocation for Student {student.usn}"}


@router.post("/auto-allocate", status_code=status.HTTP_200_OK)
def auto_allocate(
    payload: mentoring_schemas.AutoAllocateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Any:
    """Balanced auto-allocation of unassigned students (Admin only)."""
    if current_user.role != "Admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Admins can trigger auto-allocation"
        )

    student_q = db.query(Student).filter(Student.mentor_id.is_(None))
    if payload.department:
        student_q = student_q.filter(Student.department == payload.department)
    unassigned = student_q.order_by(Student.usn.asc()).all()

    by_dept: dict[str, list[Student]] = {}
    for student in unassigned:
        by_dept.setdefault(student.department, []).append(student)

    assignments = []
    warnings = []
    skipped_count = 0
    for department, dept_students in by_dept.items():
        mentors = db.query(Mentor).filter(Mentor.department == department).all()
        heap: list[tuple[int, int, Mentor]] = []
        for mentor in mentors:
            load = db.query(Student).filter(Student.mentor_id == mentor.id).count()
            if load < mentor.max_mentees:
                heapq.heappush(heap, (load, mentor.id, mentor))

        if not heap:
            skipped_count += len(dept_students)
            warnings.append(f"No available mentor capacity in {department}.")
            continue

        capacity_warning_added = False
        for student in dept_students:
            if not heap:
                skipped_count += 1
                if not capacity_warning_added:
                    warnings.append(f"No available mentor capacity in {department}.")
                    capacity_warning_added = True
                continue

            load, mentor_id, mentor = heapq.heappop(heap)
            if not payload.dry_run:
                student.mentor_id = mentor.id
            assignments.append({
                "student_id": student.id,
                "usn": student.usn,
                "mentor_id": mentor_id,
                "department": department,
            })

            if load + 1 < mentor.max_mentees:
                heapq.heappush(heap, (load + 1, mentor_id, mentor))

    if not payload.dry_run:
        db.commit()

    return {
        "dry_run": payload.dry_run,
        "assigned_count": len(assignments),
        "skipped_count": skipped_count,
        "assignments": assignments,
        "warnings": warnings,
    }