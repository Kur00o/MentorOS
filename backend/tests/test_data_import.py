"""Data import pipeline: readers, detection, mentor resolution, merge and
quarantine rules, and idempotent loading. All data is synthetic."""
from __future__ import annotations

import io
import zipfile
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.core.database import Base
from backend.app.data_import.extract import extract_all
from backend.app.data_import.load import load_plan
from backend.app.data_import.mentors import MentorRef, MentorResolver, canonical_name, email_name, read_approvals
from backend.app.data_import.normalize import clean_mentor_names, name_key, parse_blob
from backend.app.data_import.pipeline import academic_position, build_plan
from backend.app.data_import.readers import Workbook
from backend.app.data_import.service import adhoc_sources, prepare
from backend.app.data_import.specs import detect_layout, load_config
from backend.app.admin.demo_data import purge_synthetic
from backend.app.models import Allocation, DataBatch, Department, Mentor, MentorAlias, Student, User

TODAY = date(2026, 12, 5)

CONFIG = """
[institution]
official_email_domain = "college.test"
program_years = { regular = 4, lateral = 3 }

[departments]
AAA = "Department A"
BBB = "Department B"

[merge]
allocation = ["MAIN", "SIDE"]
identity   = ["MAIN", "SIDE"]
contact    = ["SIDE", "MAIN"]

[[source]]
id = "main-2024"
file = "main"
sheet = "csv"
branch = "AAA"
cohort = "2024-25"
tag = "MAIN"
first_row = 2
columns = { prn = "A", student_name = ["B"], mentor_name = ["C"], mentor_email = ["D"], student_phone = "E" }

[[source]]
id = "side-2024"
file = "side"
sheet = "csv"
branch = "AAA"
cohort = "2024-25"
tag = "SIDE"
first_row = 2
columns = { prn = "A", student_name = ["B"], student_phone = "C", parent_phone = "D", student_email = ["E"], mentor_name = ["F"], mentor_email = ["G"] }

[[source]]
id = "old-2021"
file = "old"
sheet = "csv"
branch = "BBB"
cohort = "2021-22"
tag = "OLD"
first_row = 2
columns = { prn = "A", student_name = ["B"], parent_phone = "C", mentor_name = ["D"], mentor_email = ["E"] }
"""


def csv_bytes(rows: list[list[str]]) -> bytes:
    return ("\n".join(",".join(r) for r in rows) + "\n").encode()


@pytest.fixture()
def cfg(tmp_path: Path):
    p = tmp_path / "test.toml"
    p.write_text(CONFIG, encoding="utf-8")
    return load_config([p])


def books(**files: list[list[str]]) -> dict[str, Workbook]:
    return {f"{k}.csv": Workbook(csv_bytes(v), name=f"{k}.csv") for k, v in files.items()}


MAIN = [
    ["PRN", "Name", "Mentor", "Mentor email", "Phone"],
    ["1032240001", "asha rao", "Prof. Meena Kale", "meena.kale@college.test", ""],
    ["1032240003", "Kiran Joshi", "Meena Kaale", "", ""],                    # spelling variant: needs approval
    ["1032240002", "Ravi Shah", "Meena Kale", "", ""],                       # exact name seen with an email elsewhere
    ["1032240004", "Dev Patil", "Arun Desai / Meena Kale", "", ""],           # multiple mentors
    ["", "No Prn Person", "Meena Kale", "", ""],                              # quarantined
    ["1032240006", "Twice Listed", "Arun Desai", "ARUN.DESAI@college.test", ""],
    ["1032240006", "Twice Listed", "Arun Desai", "ARUN.DESAI@college.test", ""],  # identical duplicate: merged
    ["1032240007", "Clash Case", "Arun Desai", "arun.desai@college.test", ""],
    ["1032240007", "Clash Case", "Meena Kale", "meena.kale@college.test", ""],    # conflicting duplicate: quarantined
]
SIDE = [
    ["PRN", "Name", "Phone", "Parent phone", "Email", "Mentor", "Mentor email"],
    ["1032240001", "Asha Rao", "9800000001", "9800000101", "asha@college.test", "Arun Desai", "arun.desai@college.test"],
    ["1032240002", "", "9800000002", "", "ravi.personal@mail.test", "", ""],
]


# ── normalisation and readers ───────────────────────────────────────────────
def test_mentor_email_carries_down_a_block(cfg):
    rows = [MAIN[0], ["1032240011", "A One", "Meena Kale", "meena.kale@college.test", ""], ["1032240012", "B Two", "Meena Kale", "", ""]]
    recs = extract_all(books(main=rows), cfg).records
    assert recs[1].mentor_email == "meena.kale@college.test"  # sheets often fill contact only on a block's first row


def test_name_key_and_blob():
    assert name_key("Prof. Aditi  Jahagirdar.") == "aditi jahagirdar"
    info = parse_blob("OLD MENTOR - A B\nNEW MENTOR - Dr. Neha Rane\n98765 43210\nneha.rane@college.test")
    assert info.names == ["Neha Rane"] and info.email == "neha.rane@college.test" and info.phone == "9876543210"


def _xlsx(rows: list[list], merges: list[str], sheet: str = "Batch 1") -> bytes:
    def cell(r, c, v):
        ref = f"{chr(65 + c)}{r + 1}"
        if v is None:
            return ""
        if isinstance(v, (int, float)):
            return f'<c r="{ref}"><v>{v}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{v}</t></is></c>'
    body = "".join(f'<row r="{r + 1}">' + "".join(cell(r, c, v) for c, v in enumerate(row)) + "</row>" for r, row in enumerate(rows))
    merge_xml = f'<mergeCells count="{len(merges)}">' + "".join(f'<mergeCell ref="{m}"/>' for m in merges) + "</mergeCells>" if merges else ""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns}><sheets><sheet name="{sheet}" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {ns}><sheetData>{body}</sheetData>{merge_xml}</worksheet>")
    return buf.getvalue()


def test_xlsx_reader_expands_merged_cells_and_numbers():
    data = _xlsx([["PRN", "Name", "Mentor"], [1032240001, "A One", "Meena Kale"], [1032240002, "B Two", None]], ["C2:C3"])
    wb = Workbook(data, name="x.xlsx")
    grid = wb.grid("Batch 1")
    assert grid[1][0] == 1032240001  # numeric PRN stays an integer, not 1.03e9
    assert grid[2][2] == "Meena Kale"  # merged mentor cell covers both students
    assert wb.find_sheet(" batch 1 ") == "Batch 1"


def test_header_detection_two_row_header_and_blob(cfg):
    grid = [
        ["Mentor allocation 2025-26", None, None, None, None, None],
        ["Sr No", "PRN No.", "Name of Student", "Div", "Student Email ID", "Mentor Details"],
        [1, 1032250001, "A One", "A", "a1@college.test", "Dr. Neha Rane\n9876543210\nneha.rane@college.test"],
        [2, 1032250002, "B Two", "A", "b2@college.test", "Dr. Neha Rane\n9876543210\nneha.rane@college.test"],
    ]
    det = detect_layout(grid, cfg.detect)
    assert det is not None and det.first_row == 2
    assert det.columns["prn"] == [1] and det.columns["student_name"] == [2] and det.columns["division"] == [3]
    assert det.columns["student_email"] == [4] and det.columns["mentor_blob"] == [5] and det.columns["serial"] == [0]


def test_header_detection_name_parts_and_mentor_columns(cfg):
    grid = [
        ["PRN", "Surname", "First Name", "Middle Name", "Parent Mobile", "Mentor Name", "Mentor Email", "Mentor Contact"],
        ["1032250003", "Rao", "Asha", "K", "9800000101", "Neha Rane", "neha.rane@college.test", "9876543210"],
    ]
    det = detect_layout(grid, cfg.detect)
    assert det.columns["student_name"] == [2, 3, 1]  # first, middle, surname: joined in that order
    assert det.columns["parent_phone"] == [4]
    assert (det.columns["mentor_name"], det.columns["mentor_email"], det.columns["mentor_phone"]) == ([5], [6], [7])


def test_header_detection_checks_contents(cfg):
    # merged headers: "Mentor Name" spans three part-columns, and the column
    # headed "Mentor Email ID" actually holds the full name
    grid = [
        ["Student ID", "Name", "Mentor Name", "Mentor Name", "Mentor Name", "Mentor Email ID", "Mentor Email ID", "Remarks"],
        ["1032250005", "D Four", "Neha", "S", "Rane", "Neha S Rane", "neha.rane@college.test", ""],
        ["1032250006", "E Five", "Neha", "S", "Rane", "Neha S Rane", "neha.rane@college.test", ""],
    ]
    det = detect_layout(grid, cfg.detect)
    assert det.columns["prn"] == [0]  # "Student ID" is the PRN
    assert det.columns["mentor_name"] == [5] and det.columns["mentor_name_parts"] == [2, 3, 4]
    assert det.columns["mentor_email"] == [6]
    assert any("holds no emails" in w for w in det.warnings)


def test_header_detection_warns_on_empty_key_column(cfg):
    grid = [["PRN", "Name", "Mentor Name"], ["1032250007", "F Six", None], ["1032250008", "G Seven", None]]
    det = detect_layout(grid, cfg.detect)
    assert any("is empty" in w for w in det.warnings)


def test_adhoc_sources_from_detected_headers(cfg):
    b = books(newfile=[["PRN", "Student Name", "Mentor Name", "Mentor Email"], ["1032250004", "C Three", "Neha Rane", "neha.rane@college.test"]])
    specs, report = adhoc_sources(b, cfg, branch="aaa", cohort="2025-26")
    assert len(specs) == 1 and specs[0].branch == "AAA" and report[0]["detected"]
    prep = prepare(b, cfg, sources=specs, today=TODAY)
    assert prep.plan.students["1032250004"].mentor_email == "neha.rane@college.test"


# ── mentor resolution ───────────────────────────────────────────────────────
def test_mentor_resolution_email_first_then_exact_name_never_fuzzy():
    refs = [
        MentorRef(["Meena Kale"], "meena.kale@college.test", "", "AAA"),
        MentorRef(["Meena Kale"], "", "", "AAA"),
        MentorRef(["Meena Kaale"], "", "", "AAA"),
        MentorRef(["Somebody Else"], "", "", "AAA"),
        MentorRef([], "", "", "AAA"),
    ]
    results, plans, review = MentorResolver(refs).run()
    assert [r.method for r in results] == ["email", "exact_name", "unresolved", "unresolved", "none"]
    assert results[1].email == "meena.kale@college.test"
    variant = next(r for r in review if r.spelling == "Meena Kaale")
    assert variant.status == "needs_approval" and variant.suggested_email == "meena.kale@college.test"
    assert next(r for r in review if r.spelling == "Somebody Else").suggested_email == ""
    assert plans["meena.kale@college.test"].students == 2


def test_approved_alias_and_ambiguous_names():
    refs = [
        MentorRef(["Sam Roy"], "sam.roy@college.test", "", "AAA"),
        MentorRef(["Sam Roy"], "s.roy@college.test", "", "BBB"),
        MentorRef(["Sam Roy"], "", "", "AAA"),
        MentorRef(["Meena Kaale"], "", "", "AAA"),
    ]
    approvals = read_approvals([{"spelling": "Meena Kaale", "name_key": "", "approve": "yes", "approved_email": "Meena.Kale@college.test"},
                                {"spelling": "Ignored", "approve": "", "approved_email": "x@college.test"}])
    assert approvals == {"meena kaale": "meena.kale@college.test"}
    results, _, _ = MentorResolver(refs, aliases=approvals).run()
    assert results[2].method == "ambiguous" and results[2].email is None
    assert results[3].method == "approved_alias" and results[3].email == "meena.kale@college.test"


def test_multiple_mentors_uses_first_name_and_ignores_unproven_email():
    refs = [
        MentorRef(["Arun Desai"], "arun.desai@college.test", "", "AAA"),
        MentorRef(["Arun Desai", "Meena Kale"], "meena.kale@college.test", "", "AAA", multiple=True),
    ]
    results, _, _ = MentorResolver(refs).run()
    assert results[1].email == "arun.desai@college.test"


def test_existing_mentor_accounts_resolve_names():
    results, plans, _ = MentorResolver([MentorRef(["Neha Rane"], "", "", "AAA")], known={"Neha.Rane@college.test": "Neha Rane"}).run()
    assert results[0].email == "neha.rane@college.test" and plans["neha.rane@college.test"].existing


@pytest.mark.parametrize("raw,expected", [
    ("Newly Assigned Mentor: Dr. Meena Kale Previous Mentor Dr. Arun Desai", ["Meena Kale"]),
    ("Newly Assigned Mentor: Prof. Sam Roy", ["Sam Roy"]),
    ("Mentor: Dr. Neha Rane", ["Neha Rane"]),
    ("OLD MENTOR Dr. Arun Desai NEW MENTOR Prof. Meena Kale", ["Meena Kale"]),
    ("Prof. Sam Roy (previous mentor: Dr. Arun Desai)", ["Sam Roy"]),
    ("Mentore Rao", ["Mentore Rao"]),
    ("Dr. Meena Kale / Prof. Sam Roy", ["Meena Kale", "Sam Roy"]),
])
def test_mentor_cells_lose_assignment_labels(raw, expected):
    assert clean_mentor_names(raw) == expected


def test_canonical_mentor_name_follows_the_email():
    from collections import Counter
    assert email_name("meena.kale@college.test") == "Meena Kale"
    assert email_name("mk2@college.test") == "" and email_name("a.b@college.test") == ""
    # a sheet typo gives way to the spelling in the email
    assert canonical_name("shraddha.shah@college.test", Counter({"Sharaddha Shah": 9})) == "Shraddha Shah"
    # a spelling that agrees with the email wins even when rarer
    assert canonical_name("sonali.potadar@college.test", Counter({"Sonali Potdar": 9, "Sonali Potadar": 2})) == "Sonali Potadar"
    # a fuller name (middle name) the email abbreviates is kept
    assert canonical_name("rohit.gupta@college.test", Counter({"Rohit Kumar Gupta": 3})) == "Rohit Kumar Gupta"
    # an address that is not a name falls back to the most common spelling
    assert canonical_name("cs.office@college.test", Counter({"Anita Sharma": 4})) == "Anita Sharma"
    refs = [MentorRef(["Newly Assigned Mentor: Sharaddha Shah"], "shraddha.shah@college.test", "", "AAA")]
    refs[0].names = clean_mentor_names(refs[0].names[0])
    _, plans, review = MentorResolver(refs).run()
    assert plans["shraddha.shah@college.test"].full_name == "Shraddha Shah"
    assert [r.spelling for r in review] == ["Sharaddha Shah"]


# ── merge, quarantine and cohorts ───────────────────────────────────────────
def plan_for(cfg, alumni="skip", approvals=None, **files):
    ext = extract_all(books(**files), cfg)
    return build_plan(ext.records, cfg, today=TODAY, alumni=alumni, aliases=approvals)


def test_merge_rules_and_quarantine(cfg):
    plan = plan_for(cfg, main=MAIN, side=SIDE)
    asha = plan.students["1032240001"]
    assert asha.full_name == "Asha Rao"  # identity from MAIN (cleaned capitalisation)
    assert asha.mentor_email == "meena.kale@college.test"  # allocation from MAIN, not SIDE
    assert "sources_disagree_on_mentor" in asha.notes
    assert asha.phone == "9800000001" and asha.parent_phone == "9800000101"  # contacts filled from SIDE
    assert asha.email_official == "asha@college.test"
    ravi = plan.students["1032240002"]
    assert ravi.full_name == "Ravi Shah"  # SIDE's blank name never overwrites
    assert ravi.email_personal == "ravi.personal@mail.test" and ravi.email_official == ""
    assert ravi.mentor_email == "meena.kale@college.test" and ravi.mentor_method == "exact_name"
    dev = plan.students["1032240004"]
    assert dev.needs_review and dev.extra_mentors == ["Meena Kale"]
    assert "1032240006" in plan.students and plan.stats["duplicate_rows_merged"] == 1
    reasons = sorted(e.reason for e in plan.errors)
    assert reasons.count("duplicate_prn_in_sheet_with_different_details") == 2
    assert "missing_or_invalid_prn" in reasons
    assert "mentor_unresolved" in reasons  # "Meena Kaale" until approved
    assert "1032240003" in plan.students and plan.students["1032240003"].mentor_email is None


def test_approval_resolves_variant(cfg):
    plan = plan_for(cfg, approvals={"meena kaale": "meena.kale@college.test"}, main=MAIN)
    assert plan.students["1032240003"].mentor_email == "meena.kale@college.test"
    assert not [e for e in plan.errors if e.reason == "mentor_unresolved"]


def test_prn_in_two_branches_is_quarantined(cfg):
    old = [["PRN", "Name", "Parent", "Mentor", "Mentor email"], ["1032240001", "Asha Rao", "9800000101", "Old Mentor", "old.m@college.test"]]
    plan = plan_for(cfg, alumni="import", main=MAIN, old=old)
    assert "1032240001" not in plan.students
    assert any(e.reason.startswith("prn_in_multiple_branches_or_years") for e in plan.errors)


@pytest.mark.parametrize("cohort,entry,expected", [
    ("2026-27", "regular", (1, "active")), ("2026-27", "lateral", (3, "active")),
    ("2023-24", "regular", (7, "active")), ("2022-23", "regular", (8, "graduated")),
    ("2023-24", "lateral", (8, "graduated")),
])
def test_academic_position(cohort, entry, expected):
    assert academic_position(cohort, entry, TODAY, {"regular": 4, "lateral": 3}) == expected
    assert academic_position("2026-27", "regular", date(2027, 2, 1), {"regular": 4})[0] == 2


def test_graduated_cohorts_skip_or_import(cfg):
    old = [["PRN", "Name", "Parent", "Mentor", "Mentor email"],
           ["1032210001", "Old Student", "9800000999", "Old Mentor", "old.m@college.test"],
           ["", "Old No Prn", "", "Old Mentor", ""]]
    skipped = plan_for(cfg, old=old)
    assert not skipped.students and not skipped.errors  # nothing reported for skipped graduates
    imported = plan_for(cfg, alumni="import", old=old)
    st = imported.students["1032210001"]
    assert st.status == "graduated" and st.semester == 8 and st.parent_phone == ""


# ── loading ─────────────────────────────────────────────────────────────────
@pytest.fixture()
def iso_db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(eng, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()
    yield s
    s.close()
    eng.dispose()


def _load(db, cfg, approvals=None, alumni="skip", **files):
    prep = prepare(books(**files), cfg, db=db, approvals=approvals, alumni=alumni, today=TODAY)
    res = load_plan(db, prep.plan, cfg, new_aliases=prep.new_aliases)
    db.commit()
    return prep, res


def _counts(db):
    return tuple(db.scalar(select(func.count()).select_from(m)) for m in (User, Mentor, Student, Allocation, MentorAlias))


def test_load_is_idempotent_and_assigns_mentors(iso_db, cfg):
    prep, res = _load(iso_db, cfg, main=MAIN, side=SIDE)
    assert res.stats["students_created"] == len(prep.plan.students)
    first = _counts(iso_db)
    _, res2 = _load(iso_db, cfg, main=MAIN, side=SIDE)
    assert _counts(iso_db) == first
    assert res2.stats.get("students_created", 0) == 0 and res2.stats.get("mentor_accounts_created", 0) == 0

    asha = iso_db.scalar(select(Student).where(Student.usn == "1032240001"))
    meena = iso_db.scalar(select(User).where(User.email == "meena.kale@college.test"))
    assert meena.role == "mentor" and asha.mentor_id == meena.mentor_profile.id
    assert asha.user is not None and asha.user.email == "asha@college.test" and asha.user.role == "student"
    assert asha.full_name == "Asha Rao" and asha.semester == 5 and asha.cohort_year == "2024-25"
    ravi = iso_db.scalar(select(Student).where(Student.usn == "1032240002"))
    assert ravi.user_id is None and ravi.email_personal == "ravi.personal@mail.test"  # no official email: no account
    alloc = iso_db.scalar(select(Allocation).where(Allocation.student_id == asha.id))
    assert alloc.method == "import" and alloc.academic_year == "2024-25" and alloc.ended_at is None
    dev = iso_db.scalar(select(Student).where(Student.usn == "1032240004"))
    assert iso_db.scalar(select(Allocation.needs_review).where(Allocation.student_id == dev.id))


def test_import_into_demo_department_then_remove_demo_data(iso_db, cfg):
    demo = DataBatch(label="synthetic-demo-test", kind="synthetic")
    iso_db.add(demo)
    iso_db.flush()
    tag = {"is_synthetic": True, "batch_id": demo.id}
    dept = Department(code="AAA", name="Demo Department", **tag)
    iso_db.add(dept)
    iso_db.flush()
    mu = User(email="mentor@demo.test", full_name="Demo Mentor", role="mentor", department_id=dept.id, **tag)
    iso_db.add(mu)
    iso_db.flush()
    dm = Mentor(user_id=mu.id, department_id=dept.id, **tag)
    iso_db.add(dm)
    iso_db.flush()
    iso_db.add(Student(usn="DEMO0001", full_name="Demo Student", department_id=dept.id, semester=3, mentor_id=dm.id, **tag))
    iso_db.commit()

    _, res = _load(iso_db, cfg, main=MAIN, side=SIDE)
    assert res.stats["departments_adopted_from_demo"] == 1
    iso_db.refresh(dept)
    assert not dept.is_synthetic and dept.name == cfg.departments.get("AAA", "Demo Department")
    real = (iso_db.scalar(select(func.count(Student.id))) - 1, iso_db.scalar(select(func.count(Mentor.id))) - 1)

    counts = purge_synthetic(iso_db)
    iso_db.commit()
    assert counts["students"] == 1 and counts["mentors"] == 1 and counts["users"] == 1 and counts["departments"] == 0
    assert iso_db.scalar(select(func.count(Student.id)).where(Student.is_synthetic.is_(True))) == 0
    assert (iso_db.scalar(select(func.count(Student.id))), iso_db.scalar(select(func.count(Mentor.id)))) == real
    assert iso_db.get(Department, dept.id) is not None
    assert iso_db.scalar(select(func.count(DataBatch.id)).where(DataBatch.kind == "synthetic")) == 0
    asha = iso_db.scalar(select(Student).where(Student.usn == "1032240001"))
    assert asha.mentor is not None and asha.department_id == dept.id


def test_remove_demo_data_keeps_a_demo_department_real_rows_use(iso_db):
    dept = Department(code="ZZZ", name="Demo Z", is_synthetic=True)
    iso_db.add(dept)
    iso_db.flush()
    iso_db.add(Student(usn="1032990001", full_name="Real Student", department_id=dept.id, semester=1))
    iso_db.commit()
    counts = purge_synthetic(iso_db)
    iso_db.commit()
    assert counts["departments_kept"] == 1 and counts["departments"] == 0
    iso_db.refresh(dept)
    assert dept.is_synthetic is False


def test_blank_never_overwrites_and_staff_roles_are_kept(iso_db, cfg):
    dept = Department(code="AAA", name="Department A")
    iso_db.add(dept)
    iso_db.flush()
    staff = User(email="Meena.Kale@college.test", full_name="Dr Meena Kale", role="admin", department_id=dept.id)
    iso_db.add(staff)
    iso_db.commit()
    _load(iso_db, cfg, main=MAIN, side=SIDE)
    iso_db.refresh(staff)
    assert staff.role == "admin" and staff.full_name == "Dr Meena Kale"  # existing account: role and name untouched
    assert iso_db.scalar(select(func.count(User.id)).where(func.lower(User.email) == "meena.kale@college.test")) == 1
    # second import without the SIDE file: contact details must survive
    _load(iso_db, cfg, main=MAIN)
    asha = iso_db.scalar(select(Student).where(Student.usn == "1032240001"))
    assert asha.phone == "9800000001" and asha.guardian_phone == "9800000101"


def test_app_reassignment_survives_reimport_and_aliases_are_saved(iso_db, cfg):
    _load(iso_db, cfg, main=MAIN)
    asha = iso_db.scalar(select(Student).where(Student.usn == "1032240001"))
    arun = iso_db.scalar(select(Mentor).join(User).where(User.email == "arun.desai@college.test"))
    iso_db.add(Allocation(student_id=asha.id, mentor_id=arun.id, method="manual"))
    asha.mentor_id = arun.id
    iso_db.commit()
    _, res = _load(iso_db, cfg, approvals={"meena kaale": "meena.kale@college.test"}, main=MAIN)
    iso_db.refresh(asha)
    assert asha.mentor_id == arun.id and res.stats["kept_app_reassignments"] >= 1
    assert iso_db.scalar(select(MentorAlias.alias)) == "meena kaale"
    kiran = iso_db.scalar(select(Student).where(Student.usn == "1032240003"))
    assert kiran.mentor_id is not None
    # next run needs no approval file: the stored alias is used
    prep = prepare(books(main=MAIN), cfg, db=iso_db, today=TODAY)
    assert prep.plan.students["1032240003"].mentor_method == "approved_alias" and not prep.new_aliases


def test_graduated_import_ends_allocation(iso_db, cfg):
    old = [["PRN", "Name", "Parent", "Mentor", "Mentor email"], ["1032210001", "Old Student", "9800000999", "Old Mentor", "old.m@college.test"]]
    _load(iso_db, cfg, alumni="import", old=old)
    st = iso_db.scalar(select(Student).where(Student.usn == "1032210001"))
    assert st.status == "graduated" and st.mentor_id is None and st.guardian_phone is None
    assert iso_db.scalar(select(Allocation.ended_at).where(Allocation.student_id == st.id)) is not None


def test_bundled_config_is_valid():
    cfg = load_config()
    assert cfg.sources and all(s.branch and s.cohort for s in cfg.sources)
    assert set(cfg.departments) >= {s.branch for s in cfg.sources}
