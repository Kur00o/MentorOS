"""Admin upload of mentor-allocation spreadsheets, and mentor aliases.

Stateless two-step flow (serverless-friendly): the client uploads the files to
/preview, reviews the summary, errors and unmatched mentor spellings, then
uploads the same files to /commit with any spelling approvals."""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.audit import audit
from backend.app.core.database import get_db
from backend.app.core.deps import Principal, require_roles
from backend.app.core.errors import bad_request, not_found
from backend.app.data_import import reports
from backend.app.data_import.extract import match_workbook
from backend.app.data_import.load import load_plan
from backend.app.data_import.normalize import name_key
from backend.app.data_import.readers import SUPPORTED, ReadError, Workbook
from backend.app.data_import.service import Prepared, adhoc_sources, prepare
from backend.app.data_import.pipeline import COHORT_RE
from backend.app.data_import.specs import load_config
from backend.app.models import Department, Mentor, MentorAlias, User
from backend.app.students.service import iso

router = APIRouter()

MAX_FILES = 20
MAX_BYTES = 8 * 1024 * 1024


async def _books(files: list[UploadFile]) -> dict[str, Workbook]:
    if not files:
        raise bad_request("Choose at least one file", code="invalid_file")
    if len(files) > MAX_FILES:
        raise bad_request(f"Upload at most {MAX_FILES} files at once", code="invalid_file")
    books, total = {}, 0
    for f in files:
        name = f.filename or "upload"
        if not name.lower().endswith(SUPPORTED):
            raise bad_request(f"{name}: use .xlsx, .xls or .csv", code="invalid_file")
        data = await f.read()
        total += len(data)
        if total > MAX_BYTES:
            raise bad_request("Files must total under 8 MB", code="invalid_file")
        try:
            books[name] = Workbook(data, name=name)
        except ReadError as exc:
            raise bad_request(f"{name}: {exc}", code="invalid_file") from exc
    return books


def _approvals(raw: Optional[str]) -> dict[str, str]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise bad_request("approvals must be JSON") from exc
    if not isinstance(data, dict):
        raise bad_request("approvals must map a spelling to a mentor email")
    out = {}
    for spelling, email in data.items():
        key, email = name_key(str(spelling)), str(email).strip().lower()
        if key and "@" in email:
            out[key] = email
    return out


def _run(db: Session, p: Principal, books: dict[str, Workbook], *, alumni: str, branch: Optional[str], cohort: Optional[str],
         entry: str, approvals: dict[str, str]) -> tuple[Prepared, list[dict]]:
    cfg = load_config()
    detection: list[dict] = []
    sources = None
    matched = [s for s in cfg.sources if match_workbook(s, books)]
    if not matched:
        if not branch or not cohort:
            raise bad_request("These files are not described by the import configuration. Choose the branch and intake "
                              "cohort so their columns can be detected from the headers.", code="needs_branch_cohort")
        if not COHORT_RE.match(cohort):
            raise bad_request("Cohort must look like 2025-26")
        sources, detection = adhoc_sources(books, cfg, branch=branch, cohort=cohort, entry=entry)
        if not sources:
            raise bad_request("No sheet with a PRN and a student-name column was found.", code="nothing_detected")
    prep = prepare(books, cfg, db=db, alumni=alumni, approvals=approvals, sources=sources)
    return prep, detection


def _response(prep: Prepared, detection: list[dict], *, dry_run: bool, alumni: str, load_stats: dict | None = None) -> dict:
    plan = prep.plan
    return {
        "dry_run": dry_run,
        "stats": dict(plan.stats),
        "sheets": prep.extract.sheets,
        "unmatched_sheets": prep.extract.unmatched,
        "detection": detection,
        "graduated_skipped": dict(plan.alumni_skipped),
        "error_count": len(plan.errors),
        "error_reasons": _reasons(plan),
        "unmatched_mentors": [
            {"spelling": r.spelling, "students": r.students, "branches": r.branches, "status": r.status,
             "suggested_email": r.suggested_email, "suggested_name": r.suggested_name, "similarity": r.similarity, "notes": r.notes}
            for r in plan.review if r.status in ("needs_approval", "ambiguous_name")
        ],
        "mentors": [{"email": m.email, "name": m.full_name, "department": m.department, "students": m.students, "existing": m.existing}
                    for m in sorted(plan.mentors.values(), key=lambda m: m.full_name)],
        "errors_csv": reports.errors_csv(plan),
        "review_csv": reports.review_csv(plan),
        "summary": reports.summary_text(plan, prep.extract.sheets, unmatched=prep.extract.unmatched, missing=[],
                                        dry_run=dry_run, alumni=alumni, load_stats=load_stats),
        "load": load_stats,
    }


def _reasons(plan) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in plan.errors:
        k = e.reason.split("(")[0]
        out[k] = out.get(k, 0) + 1
    return out


@router.get("/allocation-import/config")
def import_config(p: Principal = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    cfg = load_config()
    depts = db.scalars(select(Department).order_by(Department.code)).all()
    return {
        "branches": sorted({d.code for d in depts} | set(cfg.departments)),
        "official_email_domain": cfg.official_domain,
        "sources": [{"id": s.id, "display": s.display, "sheet": s.sheet.strip(), "branch": s.branch, "cohort": s.cohort}
                    for s in cfg.sources],
    }


@router.post("/allocation-import/preview")
async def preview(alumni: str = Form("skip"), branch: Optional[str] = Form(None), cohort: Optional[str] = Form(None),
                  entry: str = Form("regular"), approvals: Optional[str] = Form(None), files: list[UploadFile] = File(...),
                  p: Principal = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    if alumni not in ("skip", "import") or entry not in ("regular", "lateral"):
        raise bad_request("alumni must be skip|import and entry regular|lateral")
    books = await _books(files)
    prep, detection = _run(db, p, books, alumni=alumni, branch=branch, cohort=cohort, entry=entry, approvals=_approvals(approvals))
    db.rollback()  # preview never writes
    return _response(prep, detection, dry_run=True, alumni=alumni)


@router.post("/allocation-import/commit")
async def commit(request: Request, alumni: str = Form("skip"), branch: Optional[str] = Form(None), cohort: Optional[str] = Form(None),
                 entry: str = Form("regular"), approvals: Optional[str] = Form(None), files: list[UploadFile] = File(...),
                 p: Principal = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    if alumni not in ("skip", "import") or entry not in ("regular", "lateral"):
        raise bad_request("alumni must be skip|import and entry regular|lateral")
    books = await _books(files)
    prep, detection = _run(db, p, books, alumni=alumni, branch=branch, cohort=cohort, entry=entry, approvals=_approvals(approvals))
    cfg = load_config()
    try:
        result = load_plan(db, prep.plan, cfg, actor_id=p.id, new_aliases=prep.new_aliases,
                           filename=", ".join(sorted(books))[:255], source="upload")
        db.commit()
    except Exception:
        db.rollback()
        raise
    prep.plan.errors += result.errors
    audit(db, p.id, "import_mentor_allocation", "import_job", result.job_id,
          {"students": prep.plan.stats["students"], "allocations": prep.plan.stats["allocations"], "errors": len(prep.plan.errors)}, request)
    stats = {**result.stats, "batch_id": result.batch_id, "import_job_id": result.job_id}
    return _response(prep, detection, dry_run=False, alumni=alumni, load_stats=stats)


# ── mentor aliases ──────────────────────────────────────────────────────────
class AliasIn(BaseModel):
    spelling: str = Field(min_length=2, max_length=160)
    mentor_id: int


def _alias_row(a: MentorAlias, mentor_user: User, approver: Optional[User]) -> dict:
    return {"id": a.id, "alias": a.alias, "mentor_id": a.mentor_id, "mentor_name": mentor_user.full_name, "mentor_email": mentor_user.email,
            "approved_by": approver.full_name if approver else None, "approved_at": iso(a.approved_at)}


@router.get("/mentor-aliases")
def list_aliases(p: Principal = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    approver = User.__table__.alias("approver")
    stmt = (select(MentorAlias, User, approver.c.full_name).join(Mentor, Mentor.id == MentorAlias.mentor_id)
            .join(User, User.id == Mentor.user_id).outerjoin(approver, approver.c.id == MentorAlias.approved_by)
            .order_by(MentorAlias.alias))
    return [{**_alias_row(a, u, None), "approved_by": appr} for a, u, appr in db.execute(stmt).all()]


@router.post("/mentor-aliases", status_code=201)
def add_alias(body: AliasIn, request: Request, p: Principal = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    mentor = db.get(Mentor, body.mentor_id)
    if mentor is None:
        raise not_found("Mentor")
    key = name_key(body.spelling)
    if not key:
        raise bad_request("The spelling has no letters")
    a = db.scalar(select(MentorAlias).where(MentorAlias.alias == key))
    if a is None:
        a = MentorAlias(alias=key, mentor_id=mentor.id, approved_by=p.id)
        db.add(a)
    else:
        a.mentor_id, a.approved_by = mentor.id, p.id
    db.commit()
    audit(db, p.id, "mentor_alias_set", "mentor", mentor.id, {"alias": key}, request)
    return _alias_row(a, mentor.user, p.user)


@router.delete("/mentor-aliases/{alias_id}", status_code=204)
def delete_alias(alias_id: int, request: Request, p: Principal = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    a = db.get(MentorAlias, alias_id)
    if a is None:
        raise not_found("Alias")
    db.delete(a)
    db.commit()
    audit(db, p.id, "mentor_alias_delete", "mentor", a.mentor_id, {"alias": a.alias}, request)
