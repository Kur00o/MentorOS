# Database schema — MentorOS

Source of truth: SQLAlchemy models in `backend/app/models/` and the Alembic migrations in `backend/alembic/versions/` (`0001_core` baseline, `0002_data_import`, `0003_remove_hod`). All tables live in `public` with RLS enabled (deny-by-default; only the API role reads them). Every data table carries `is_synthetic` + `batch_id` for provenance.

| Area | Tables |
| --- | --- |
| Organisation & identity | `data_batches`, `departments`, `academic_terms`, `users` (role ∈ student/mentor/admin, `auth_user_id` → Supabase Auth), `mentors` (capacity, accepting), `mentor_aliases` (approved name spellings used by imports), `students` (USN = university PRN, own name and contact details, cohort year, division, roll no, semester, guardian, CGPA/SGPA, backlogs, latest score mirror; `user_id` is null until the student has a sign-in account), `student_consents` (academic/attendance/placement/wellness) |
| Signals | `subjects`, `attendance_records` (cumulative per subject/term), `attendance_weekly`, `mark_records` (internals), `semester_results` (SGPA, backlogs), `lms_activity` (term), `lms_weekly`, `placement_profiles`, `placement_offers` |
| Scoring & risk | `student_success_scores` (append-only history with components), `risk_alerts` (rule, severity, evidence JSON, open/acknowledged/resolved) |
| Mentoring | `allocations` (history: who/when/how/why; imports set `academic_year` and `needs_review`, unique per student and academic year), `meetings` (requested/scheduled/completed/cancelled/no_show), `meeting_logs` (summary, topics, action items, mood, private notes) |
| System | `notifications`, `audit_logs`, `import_jobs`, `integration_runs`, `companion_messages`, `knowledge_chunks` |

Key constraints: unique USN/email, one consent row per (student, category), one attendance row per (student, subject, term), `attended ≤ total`, `0 ≤ SGPA ≤ 10`, mentor capacity 0–60, enumerated statuses via CHECK constraints. Student → mentor allocation must stay within the department and under capacity (enforced in the API and tested).

Imports: see `docs/data-import.md`. A student's sign-in account is created only when an official (institutional) email is known; until then the profile exists without one and links automatically when an admin creates the account with the same PRN.
