
"""Rule-based early-warning detection.

Each rule is explainable (it stores the evidence it used) and idempotent:
an open alert for the same (student, rule) is refreshed instead of
duplicated, and alerts whose condition has cleared are auto-resolved.

An alert is only auto-resolved when its rule had sufficient data to be
evaluated. Missing or incomplete data does not imply that a condition cleared.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.models import (
    AttendanceRecord,
    AttendanceWeekly,
    LmsActivity,
    MarkRecord,
    Meeting,
    RiskAlert,
    SemesterResult,
    Student,
    Subject,
)
from backend.app.scoring.formula import ATTENDANCE_REQUIREMENT

RULES = {
    "low_attendance": "Attendance below the 75% requirement",
    "attendance_drop": "Attendance falling over recent weeks",
    "subject_shortage": "Subject-level attendance shortage",
    "low_internals": "Weak internal assessment marks",
    "score_drop": "Success Score dropped sharply",
    "lms_inactive": "Inactive on the LMS",
    "backlogs": "Active backlogs",
    "no_recent_meeting": "At-risk student without a recent mentor meeting",
}


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def evaluate(
    db: Session,
    student_ids: list[int],
    period: str,
    *,
    include_readiness: bool = False,
):
    """Return current findings, optionally alongside per-rule readiness."""
    now = datetime.now(timezone.utc)
    findings: dict[int, dict[str, dict]] = defaultdict(dict)
    readiness: dict[int, dict[str, bool]] = {
        sid: {rule: False for rule in RULES}
        for sid in student_ids
    }

    if not student_ids:
        return (findings, readiness) if include_readiness else findings

    students = {
        s.id: s
        for s in db.scalars(
            select(Student).where(Student.id.in_(student_ids))
        )
    }

    def fire(
        sid: int,
        rule: str,
        severity: str,
        detail: str,
        evidence: dict,
        title: Optional[str] = None,
    ):
        findings[sid][rule] = {
            "severity": severity,
            "title": title or RULES[rule],
            "detail": detail,
            "evidence": evidence,
        }

    # Attendance (overall + per subject)
    per_student: dict[int, list[tuple[str, int, int]]] = defaultdict(list)

    for sid, code, name, attended, total in db.execute(
        select(
            AttendanceRecord.student_id,
            Subject.code,
            Subject.name,
            AttendanceRecord.attended_classes,
            AttendanceRecord.total_classes,
        )
        .join(Subject, Subject.id == AttendanceRecord.subject_id)
        .where(
            AttendanceRecord.period == period,
            AttendanceRecord.student_id.in_(student_ids),
        )
    ):
        per_student[sid].append(
            (f"{code} · {name}", attended, total)
        )

    for sid, rows in per_student.items():
        valid_rows = [row for row in rows if row[2] > 0]

        if valid_rows:
            readiness[sid]["low_attendance"] = True
            readiness[sid]["subject_shortage"] = True

        att = sum(r[1] for r in valid_rows)
        tot = sum(r[2] for r in valid_rows)

        if tot:
            pct = att / tot * 100
            if pct < ATTENDANCE_REQUIREMENT:
                fire(
                    sid,
                    "low_attendance",
                    "high" if pct < 60 else "medium",
                    f"Overall attendance is {pct:.1f}%, below the "
                    f"{ATTENDANCE_REQUIREMENT:.0f}% exam-eligibility threshold.",
                    {"attendance_pct": round(pct, 1)},
                )

        short = [
            (name, attended / total * 100)
            for name, attended, total in valid_rows
            if attended / total * 100 < ATTENDANCE_REQUIREMENT
        ]

        if short and (
            att / tot * 100 >= ATTENDANCE_REQUIREMENT or len(short) >= 2
        ):
            worst = sorted(short, key=lambda x: x[1])[:3]
            fire(
                sid,
                "subject_shortage",
                "high" if len(short) >= 4 else (
                    "medium" if len(short) >= 2 else "low"
                ),
                "Below 75% in "
                + ", ".join(f"{name} ({pct:.0f}%)" for name, pct in worst)
                + ("…" if len(short) > 3 else "."),
                {
                    "subjects": [
                        {"subject": name, "pct": round(pct, 1)}
                        for name, pct in short
                    ]
                },
            )

    # Attendance trend: last 3 weeks vs the 3 before
    weekly: dict[int, list[tuple[int, int, int]]] = defaultdict(list)

    for sid, week, held, attended in db.execute(
        select(
            AttendanceWeekly.student_id,
            AttendanceWeekly.week_index,
            AttendanceWeekly.classes_held,
            AttendanceWeekly.classes_attended,
        ).where(
            AttendanceWeekly.period == period,
            AttendanceWeekly.student_id.in_(student_ids),
        )
    ):
        weekly[sid].append((week, held, attended))

    for sid, rows in weekly.items():
        rows.sort()

        if len(rows) >= 6:
            recent, before = rows[-3:], rows[-6:-3]

            recent_held = sum(x[1] for x in recent)
            previous_held = sum(x[1] for x in before)

            if recent_held > 0 and previous_held > 0:
                readiness[sid]["attendance_drop"] = True

                recent_pct = (
                    sum(x[2] for x in recent) / recent_held * 100
                )
                previous_pct = (
                    sum(x[2] for x in before) / previous_held * 100
                )

                if previous_pct - recent_pct >= 12:
                    fire(
                        sid,
                        "attendance_drop",
                        "high" if previous_pct - recent_pct >= 25 else "medium",
                        f"Attendance fell from {previous_pct:.0f}% to "
                        f"{recent_pct:.0f}% over the last three weeks.",
                        {
                            "recent_pct": round(recent_pct, 1),
                            "previous_pct": round(previous_pct, 1),
                        },
                    )

    # Internal marks below 40% in any subject
    marks: dict[tuple[int, str], list[float]] = defaultdict(
        lambda: [0.0, 0.0]
    )

    for sid, name, obtained, maximum in db.execute(
        select(
            MarkRecord.student_id,
            Subject.name,
            MarkRecord.marks_obtained,
            MarkRecord.max_marks,
        )
        .join(Subject, Subject.id == MarkRecord.subject_id)
        .where(
            MarkRecord.period == period,
            MarkRecord.student_id.in_(student_ids),
        )
    ):
        agg = marks[(sid, name)]
        agg[0] += obtained
        agg[1] += maximum

    weak: dict[int, list[tuple[str, float]]] = defaultdict(list)

    for (sid, name), (obtained, maximum) in marks.items():
        if maximum > 0:
            readiness[sid]["low_internals"] = True

            if obtained / maximum * 100 < 40:
                weak[sid].append((name, obtained / maximum * 100))

    for sid, items in weak.items():
        items.sort(key=lambda x: x[1])
        fire(
            sid,
            "low_internals",
            "high" if len(items) >= 3 else "medium",
            "Internal marks under 40% in "
            + ", ".join(
                f"{name} ({pct:.0f}%)" for name, pct in items[:3]
            )
            + ".",
            {
                "subjects": [
                    {"subject": name, "pct": round(pct, 1)}
                    for name, pct in items
                ]
            },
        )

    # LMS inactivity
    for sid, last_active in db.execute(
        select(
            LmsActivity.student_id,
            LmsActivity.last_active_at,
        ).where(
            LmsActivity.period == period,
            LmsActivity.student_id.in_(student_ids),
        )
    ):
        la = _aware(last_active)

        if la is None:
            continue

        readiness[sid]["lms_inactive"] = True

        if now - la > timedelta(days=14):
            days = (now - la).days
            fire(
                sid,
                "lms_inactive",
                "medium" if days < 28 else "high",
                f"No LMS activity for {days} days.",
                {"days_inactive": days},
            )

    # Score drop, backlogs, missing meetings
    last_meeting: dict[int, datetime] = {}

    for sid, when in db.execute(
        select(
            Meeting.student_id,
            Meeting.scheduled_at,
        ).where(
            Meeting.student_id.in_(student_ids),
            Meeting.status == "completed",
        )
    ):
        when = _aware(when)

        if when is not None and (
            sid not in last_meeting or when > last_meeting[sid]
        ):
            last_meeting[sid] = when

    # A semester result confirms that backlog data has been reported.
    result_students = set(
        db.scalars(
            select(SemesterResult.student_id)
            .where(SemesterResult.student_id.in_(student_ids))
            .distinct()
        )
    )

    for sid, st in students.items():
        readiness[sid]["score_drop"] = st.score_delta is not None
        readiness[sid]["backlogs"] = sid in result_students
        readiness[sid]["no_recent_meeting"] = (
            st.risk_category in ("green", "amber", "coral"))

        if st.score_delta is not None and st.score_delta <= -8:
            fire(
                sid,
                "score_drop",
                "high" if st.score_delta <= -15 else "medium",
                f"Success Score fell by {abs(st.score_delta):.1f} "
                "points since the last computation.",
                {"delta": st.score_delta, "score": st.success_score},
            )

        if sid in result_students and st.active_backlogs:
            fire(
                sid,
                "backlogs",
                "high" if st.active_backlogs >= 2 else "low",
                f"{st.active_backlogs} active backlog"
                f"{'s' if st.active_backlogs != 1 else ''} to clear.",
                {"active_backlogs": st.active_backlogs},
            )

        if (
            st.risk_category in ("amber", "coral")
            and st.mentor_id
        ):
            last = last_meeting.get(sid)

            if last is None or now - last > timedelta(days=45):
                fire(
                    sid,
                    "no_recent_meeting",
                    "medium" if st.risk_category == "amber" else "high",
                    (
                        "No completed mentor meeting in the last 45 days."
                        if last
                        else "No mentor meeting on record yet."
                    ),
                    {"last_meeting": last.isoformat() if last else None},
                )

    if include_readiness:
        return findings, readiness

    return findings


def detect_for_students(
    db: Session,
    student_ids: list[int],
    period: Optional[str] = None,
    on_new: Optional[Callable[[RiskAlert], None]] = None,
) -> int:
    period = period or settings.SCORING_PERIOD

    findings, readiness = evaluate(
        db,
        student_ids,
        period,
        include_readiness=True,
    )

    existing = defaultdict(dict)

    for alert in db.scalars(
        select(RiskAlert).where(
            RiskAlert.student_id.in_(student_ids),
            RiskAlert.status != "resolved",
        )
    ):
        existing[alert.student_id][alert.rule] = alert

    students = {
        s.id: s
        for s in db.scalars(
            select(Student).where(Student.id.in_(student_ids))
        )
    }

    now = datetime.now(timezone.utc)
    opened = 0

    for sid in student_ids:
        current = findings.get(sid, {})

        # Only resolve an alert when its rule had sufficient data to evaluate.
        for rule, alert in existing[sid].items():
            if rule not in current and readiness[sid].get(rule, False):
                alert.status = "resolved"
                alert.resolved_at = now
                alert.resolution_note = (
                    "Auto-resolved: condition no longer detected."
                )

        for rule, finding in current.items():
            alert = existing[sid].get(rule)

            if alert:
                alert.severity = finding["severity"]
                alert.title = finding["title"]
                alert.detail = finding["detail"]
                alert.evidence = finding["evidence"]
            else:
                st = students.get(sid)

                if st is None:
                    continue

                alert = RiskAlert(
                    student_id=sid,
                    rule=rule,
                    is_synthetic=st.is_synthetic,
                    batch_id=st.batch_id,
                    **finding,
                )
                db.add(alert)
                opened += 1

                if on_new:
                    on_new(alert)

    db.flush()
    return opened
