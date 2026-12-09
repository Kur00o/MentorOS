"""Entry points shared by the CLI and the admin upload API."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from backend.app.data_import import load as loader
from backend.app.data_import.extract import ExtractResult, extract_all
from backend.app.data_import.pipeline import ErrorRow, Plan, build_plan
from backend.app.data_import.readers import SUPPORTED, ReadError, Workbook
from backend.app.data_import.specs import ImportConfig, SourceSpec, detect_layout, file_key


def open_paths(paths: list[Path]) -> tuple[dict[str, Workbook], list[str]]:
    """Files and folders (searched recursively) → ({file name: workbook}, problems).
    A file that cannot be read is reported, not fatal; the summary then lists
    the source specs that found no sheet."""
    books: dict[str, Workbook] = {}
    problems: list[str] = []
    for p in paths:
        files = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file())
        for f in files:
            if f.suffix.lower() in SUPPORTED and not f.name.startswith(("~$", ".")):
                if f.name in books:
                    raise ValueError(f"Two input files are both named '{f.name}'")
                try:
                    books[f.name] = Workbook(f)
                except ReadError as exc:
                    problems.append(f"{f.name}: {exc}")
    return books, problems


def adhoc_sources(books: dict[str, Workbook], cfg: ImportConfig, *, branch: str, cohort: str, entry: str = "regular",
                  sheets: Optional[list[str]] = None) -> tuple[list[SourceSpec], list[dict]]:
    """Specs for files no configured source describes, from detected headers.
    Returns (specs, per-sheet detection report)."""
    specs, report = [], []
    for name, wb in books.items():
        for sheet in wb.sheet_names:
            if sheets and sheet not in sheets:
                continue
            det = detect_layout(wb.grid(sheet), cfg.detect, cfg.prn_digits)
            entry_report = {"file": name, "sheet": sheet, "detected": det is not None}
            if det is None:
                entry_report["warnings"] = ["no header row with a PRN or name column found"]
                report.append(entry_report)
                continue
            entry_report.update({
                "first_row": det.first_row + 1,
                "columns": {f: [det.headers.get(c, "") for c in cs] for f, cs in det.columns.items()},
                "unmapped": [det.headers[c] for c in det.unmatched], "warnings": det.warnings,
            })
            report.append(entry_report)
            if "prn" not in det.columns or "student_name" not in det.columns:
                continue
            specs.append(SourceSpec(id=f"upload-{file_key(name)[:20]}-{len(specs) + 1}", file=file_key(name), sheet=sheet,
                                    branch=branch.upper(), cohort=cohort, tag="upload", entry=entry,
                                    first_row=det.first_row, columns=det.columns, detected=True))
    return specs, report


@dataclass
class Prepared:
    extract: ExtractResult
    plan: Plan
    new_aliases: dict[str, str]


def prepare(books: dict[str, Workbook], cfg: ImportConfig, *, db: Optional[Session] = None, alumni: str = "skip",
            approvals: Optional[dict[str, str]] = None, sources: Optional[list[SourceSpec]] = None,
            today: Optional[date] = None, only_branches: Optional[set[str]] = None) -> Prepared:
    """Extract + plan. With `db`, existing mentors, stored aliases and departments
    inform the plan; without it (dry run) only the files and approvals are used.
    `only_branches` optionally limits the import to specific branches; other
    rows are reported, not loaded."""
    ext = extract_all(books, cfg, sources)
    outside: list[ErrorRow] = []
    if only_branches is not None:
        keep = {b.upper() for b in only_branches}
        outside = [ErrorRow("outside_your_department", r) for r in ext.records if r.branch not in keep]
        ext.records = [r for r in ext.records if r.branch in keep]
    approvals = dict(approvals or {})
    stored = loader.stored_aliases(db) if db is not None else {}
    plan = build_plan(
        ext.records, cfg, today=today, alumni=alumni,
        known_departments=loader.existing_departments(db) if db is not None else set(),
        known_mentors=loader.known_mentors(db) if db is not None else {},
        aliases={**stored, **approvals},
    )
    plan.errors = outside + plan.errors
    plan.stats["error_rows"] = len(plan.errors)
    new = {k: v for k, v in approvals.items() if stored.get(k) != v}
    return Prepared(ext, plan, new)
