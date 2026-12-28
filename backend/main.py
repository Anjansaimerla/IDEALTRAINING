import csv
import io
import logging
import os
import threading
import time
import zlib
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from backend.database import (
    Exam,
    ExamStudentAccess,
    ExamSubmission,
    LeaderboardSnapshot,
    Question,
    RateLimitEntry,
    User,
    get_db,
    init_db,
    utc_now,
)
from backend.question_generator import (
    ALL_CURRICULUM_CATEGORIES,
    ALLOWED_TECHNICAL_SUBJECTS,
    ROUND_DIFFICULTY_MAP,
    GenerationMode,
    _statement_hash,
    ensure_cbt_sections,
    ensure_questions_for_section,
    get_offline_bank_counts,
    normalize_technical_subject,
    save_questions_to_subject_bank,
    sync_offline_bank_to_db,
)
from backend.utils import (
    calculate_academic_year,
    compute_cohort_start_year,
    compute_effective_year,
    create_access_token,
    decode_access_token,
    evaluate_cbt_submission,
    hash_password,
    validate_student_password,
    verify_password,
)


logger = logging.getLogger(__name__)

_KNOWN_WEAK_SECRETS = {
    "",
    "ideal-training-dev-secret-change-in-prod",
    "ideal-training-local-prod-secret-2026",
    "replace-with-64-char-random-hex-secret",
    "change-me",
    "secret",
}


def _validate_jwt_secret_for_env() -> None:
    secret = (os.getenv("JWT_SECRET_KEY") or "").strip()
    is_prod = (
        (os.getenv("ENV") or "").strip().lower() == "production"
        or bool((os.getenv("RAILWAY_ENVIRONMENT") or "").strip())
    )
    if len(secret) < 32 or secret in _KNOWN_WEAK_SECRETS:
        msg = "JWT_SECRET_KEY is missing, weak, or shorter than 32 characters."
        if is_prod:
            raise RuntimeError(f"Production startup blocked: {msg}")
        logger.warning(msg)


def _check_rate_limit(db: Session, key: str, max_calls: int, window_sec: float = 60.0) -> None:
    try:
        now = utc_now()
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            lock_id = 830000 + (zlib.crc32(key.encode("utf-8")) % 50000)
            db.execute(text("SELECT pg_advisory_xact_lock(:lid)"), {"lid": lock_id})

        entry = db.query(RateLimitEntry).filter(RateLimitEntry.key == key).first()
        if entry is None:
            db.add(RateLimitEntry(key=key, window_start=now, count=1))
            db.commit()
            return

        ws = (
            entry.window_start
            if entry.window_start.tzinfo is not None
            else entry.window_start.replace(tzinfo=timezone.utc)
        )
        if (now - ws).total_seconds() >= window_sec:
            entry.window_start = now
            entry.count = 1
            db.query(RateLimitEntry).filter(RateLimitEntry.window_start < now - timedelta(minutes=10)).delete(
                synchronize_session=False
            )
            db.commit()
            return

        if entry.count >= max_calls:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please wait a moment and try again.",
            )
        entry.count += 1
        db.commit()
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Rate-limit check skipped due to DB error: %s", type(exc).__name__)
        db.rollback()


@asynccontextmanager
async def lifespan(_: FastAPI):
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v

    _validate_jwt_secret_for_env()
    for var_name in ("DATABASE_URL", "JWT_SECRET_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"):
        if not (os.getenv(var_name) or "").strip():
            logger.warning("Environment variable %s is not set.", var_name)
    init_db()
    yield


app = FastAPI(title="IDEAL TRAINING API", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

security = HTTPBearer(auto_error=False)


# --- Pydantic Schemas ---


class LoginRequest(BaseModel):
    identifier: str = Field(..., description="Admin username ('admin') or student reg_no")
    password: str


class StudentRegisterRequest(BaseModel):
    name: str
    reg_no: str
    branch: str
    sec: str
    current_year: int = Field(..., ge=1, le=4)
    password: str
    confirm_password: str


class ExamCreateRequest(BaseModel):
    title: str
    subject: str
    round_number: int = Field(..., ge=1, le=3)
    qualification_mark: float = Field(60.0, ge=0.0, le=100.0)
    max_attempts: int = Field(1, ge=1, le=20)
    aptitude_count: int = Field(2, ge=0, le=50)
    soft_skills_count: int = Field(2, ge=0, le=50)
    subject_count: int = Field(2, ge=0, le=50)
    marks_per_question: float = Field(4.0, gt=0.0, le=100.0)
    duration_minutes: int = Field(30, ge=1, le=240)
    aptitude_cutoff: float | None = Field(None, ge=0.0, le=100.0)
    soft_skills_cutoff: float | None = Field(None, ge=0.0, le=100.0)
    subject_cutoff: float | None = Field(None, ge=0.0, le=100.0)
    allowed_student_ids: list[int] | None = None


class ExamUpdateRequest(BaseModel):
    title: str | None = None
    subject: str | None = None
    round_number: int | None = Field(None, ge=1, le=3)
    qualification_mark: float | None = Field(None, ge=0.0, le=100.0)
    max_attempts: int | None = Field(None, ge=1, le=20)
    aptitude_count: int | None = Field(None, ge=0, le=50)
    soft_skills_count: int | None = Field(None, ge=0, le=50)
    subject_count: int | None = Field(None, ge=0, le=50)
    marks_per_question: float | None = Field(None, gt=0.0, le=100.0)
    duration_minutes: int | None = Field(None, ge=1, le=240)
    aptitude_cutoff: float | None = Field(None, ge=0.0, le=100.0)
    soft_skills_cutoff: float | None = Field(None, ge=0.0, le=100.0)
    subject_cutoff: float | None = Field(None, ge=0.0, le=100.0)
    is_active: bool | None = None
    is_finished: bool | None = None


class ExamPrepareRequest(BaseModel):
    questions_per_student: int = Field(1, ge=1, le=5)
    delay_seconds: float = Field(0.25, ge=0.0, le=5.0)
    mode: GenerationMode = "cache"
    mix_cache_percent: int = Field(50, ge=10, le=90)


class ExamAccessUpdateRequest(BaseModel):
    student_ids: list[int]
    is_allowed: bool = True


class ExamSubmitRequest(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)


class ExamProgressSaveRequest(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)
    q_states: dict[str, str] = Field(default_factory=dict)
    active_section: str | None = None
    active_index: int = Field(0, ge=0)


class StudentSectionOut(BaseModel):
    key: str
    label: str


class StudentQuestionOut(BaseModel):
    id: int
    section: str
    subject: str
    difficulty: str
    title: str
    statement: str
    options: list[str] | None = None


class StudentExamStartResponse(BaseModel):
    exam_id: int
    title: str
    subject: str
    round_number: int
    difficulty: str
    attempt_number: int
    max_attempts: int
    qualification_mark: float
    marks_per_question: float
    duration_minutes: int
    started_at: str | None = None
    draft_state: dict[str, Any] | None = None
    sections: list[StudentSectionOut]
    questions: list[StudentQuestionOut]


class CacheTopUpRequest(BaseModel):
    category: str
    round_number: int = Field(1, ge=1, le=3)
    count: int = Field(10, ge=1, le=60)


class AdminQuestionUpdateRequest(BaseModel):
    title: str | None = None
    statement: str | None = None
    options: list[str] | None = Field(None, min_length=4, max_length=4)
    correct_answer: str | None = None
    explanation: str | None = None
    is_ready: bool | None = None


class BulkQuestionItem(BaseModel):
    section: str = Field(..., pattern="^(Aptitude|Soft Skills|Subject)$")
    subject: str
    round_number: int = Field(1, ge=1, le=3)
    title: str
    statement: str
    options: list[str] = Field(..., min_length=4, max_length=4)
    correct_answer: str
    explanation: str = ""


class AddToPoolRequest(BaseModel):
    question_ids: list[int] | None = None
    generate_section: str | None = Field(None, pattern="^(Aptitude|Soft Skills|Subject)$")
    generate_count: int = Field(0, ge=0, le=20)


class ReuseExamBatchRequest(BaseModel):
    student_ids: list[int]
    subject: str
    round_number: int = Field(..., ge=1, le=3)
    title: str | None = None


class AdminStudentUpdateRequest(BaseModel):
    reg_no: str | None = None
    name: str | None = None
    branch: str | None = None
    sec: str | None = None
    new_password: str | None = Field(None, max_length=8)
    current_year: int | None = Field(None, ge=1, le=4)
    current_unlocked_round: int | None = Field(None, ge=1, le=3)
    full_training_status: bool | None = None
    is_registered: bool | None = None


# --- Auth Helpers ---


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db: Session = Depends(get_db),
) -> User:
    if not credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    try:
        payload = decode_access_token(credentials.credentials)
        user_id = int(payload["sub"])
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token.")

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found.")
    return user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required.")
    return current_user


def require_student(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "student":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Student access required.")
    return current_user


def _effective_max_attempts(exam: Exam, access: ExamStudentAccess) -> int:
    return int(exam.max_attempts) + int(getattr(access, "extra_attempts", 0) or 0)


def _resolve_student_year(u: User) -> tuple[int | None, str]:
    if u.role != "student":
        return u.calculated_year, u.study_status
    if u.cohort_start_year is not None:
        return compute_effective_year(u.cohort_start_year)
    return u.calculated_year, u.study_status


def _serialize_user(u: User, include_password: bool = False) -> dict[str, Any]:
    eff_year, eff_status = _resolve_student_year(u)
    data = {
        "id": u.id,
        "role": u.role,
        "reg_no": u.reg_no,
        "name": u.name,
        "branch": u.branch,
        "sec": u.sec,
        "joining_year": u.joining_year,
        "cohort_start_year": u.cohort_start_year,
        "calculated_year": eff_year,
        "study_status": eff_status,
        "is_registered": u.is_registered,
        "current_unlocked_round": u.current_unlocked_round,
        "full_training_status": u.full_training_status,
    }
    if include_password:
        data["plain_password"] = u.plain_password
    return data


def _recalculate_leaderboards(db: Session, exam_id: int) -> None:
    # Serialize leaderboard rebuilds per-transaction to prevent deadlocks under concurrent submissions
    db.execute(text("SELECT pg_advisory_xact_lock(:lid)"), {"lid": 910000 + exam_id})
    db.execute(text("SELECT pg_advisory_xact_lock(:lid)"), {"lid": 900000})
    now = utc_now()

    # 1. Exam-specific leaderboard
    db.query(LeaderboardSnapshot).filter(LeaderboardSnapshot.exam_id == exam_id).delete(
        synchronize_session=False
    )
    exam_accesses = (
        db.query(ExamStudentAccess, User)
        .join(User, User.id == ExamStudentAccess.student_id)
        .filter(ExamStudentAccess.exam_id == exam_id, ExamStudentAccess.attempts_used > 0)
        .order_by(
            ExamStudentAccess.best_score.desc(),
            ExamStudentAccess.attempts_used.asc(),
            User.id.asc(),
        )
        .all()
    )
    for idx, (acc, stu) in enumerate(exam_accesses, start=1):
        db.add(
            LeaderboardSnapshot(
                exam_id=exam_id,
                student_id=stu.id,
                rank=idx,
                total_score=round(acc.best_score, 2),
                rounds_qualified=max(0, stu.current_unlocked_round - 1) + (1 if stu.full_training_status else 0),
                full_training_status=stu.full_training_status,
                updated_at=now,
            )
        )

    # 2. Global leaderboard across all exams
    db.query(LeaderboardSnapshot).filter(LeaderboardSnapshot.exam_id.is_(None)).delete(
        synchronize_session=False
    )
    global_rows = (
        db.query(
            User.id,
            User.current_unlocked_round,
            User.full_training_status,
            func.coalesce(func.sum(ExamStudentAccess.best_score), 0.0).label("total_score"),
        )
        .outerjoin(ExamStudentAccess, ExamStudentAccess.student_id == User.id)
        .filter(User.role == "student")
        .group_by(User.id, User.current_unlocked_round, User.full_training_status)
        .order_by(
            func.coalesce(func.sum(ExamStudentAccess.best_score), 0.0).desc(),
            User.current_unlocked_round.desc(),
            User.id.asc(),
        )
        .all()
    )
    for idx, row in enumerate(global_rows, start=1):
        rounds_q = (3 if row.full_training_status else max(0, row.current_unlocked_round - 1))
        db.add(
            LeaderboardSnapshot(
                exam_id=None,
                student_id=row.id,
                rank=idx,
                total_score=round(float(row.total_score), 2),
                rounds_qualified=rounds_q,
                full_training_status=bool(row.full_training_status),
                updated_at=now,
            )
        )


def _allocate_disjoint_cbt_questions(
    db: Session,
    exam: Exam,
    pools: dict[str, list[Question]],
) -> None:
    accesses = (
        db.query(ExamStudentAccess)
        .filter(ExamStudentAccess.exam_id == exam.id, ExamStudentAccess.is_allowed.is_(True))
        .order_by(ExamStudentAccess.student_id.asc())
        .all()
    )
    if not accesses:
        return

    counts = {
        "Aptitude": exam.aptitude_count,
        "Soft Skills": exam.soft_skills_count,
        "Subject": exam.subject_count,
    }
    for sec, cnt in counts.items():
        if cnt > 0 and len(pools.get(sec, [])) < len(accesses) * cnt:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Not enough unique {sec} questions ({len(pools.get(sec, []))} available, {len(accesses) * cnt} required).",
            )

    cursors = {"Aptitude": 0, "Soft Skills": 0, "Subject": 0}
    for acc in accesses:
        assigned: list[int] = []
        for sec in ("Aptitude", "Soft Skills", "Subject"):
            cnt = counts[sec]
            if cnt > 0:
                c = cursors[sec]
                assigned.extend(q.id for q in pools[sec][c : c + cnt])
                cursors[sec] = c + cnt
        acc.assigned_question_ids = assigned


def _preflight_verify_and_allocate(
    db: Session,
    exam: Exam,
    delay_seconds: float = 0.2,
    force_new: bool = False,
    mode: GenerationMode = "cache",
    mix_cache_percent: int = 50,
    extra_exclude_ids: set[int] | None = None,
) -> dict[str, Any]:
    """
    Pre-flight check: look at the exact number of students `n` selected/allowed
    for this exam, compute exact section requirements (n*a, n*s, n*x), acquire
    unique questions according to `mode` ("cache" | "fresh" | "mix"), fail closed
    if insufficient, and allocate disjoint slices so every student gets unique questions.
    """
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:lid)"), {"lid": 810000 + exam.id})
    allowed_accesses = (
        db.query(ExamStudentAccess)
        .filter(ExamStudentAccess.exam_id == exam.id, ExamStudentAccess.is_allowed.is_(True))
        .order_by(ExamStudentAccess.student_id.asc())
        .all()
    )

    n_students = len(allowed_accesses)
    if n_students == 0:
        exam.questions_ready = False
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot prepare questions: 0 students are selected/allowed for this exam. Select students in the Exam Orchestrator or grant access in Access Control first.",
        )

    # Exam-to-exam freshness: exclude question IDs already assigned in any exam
    all_access_rows = db.query(ExamStudentAccess.assigned_question_ids).all()
    all_extra_rows = db.query(Exam.extra_pool_question_ids).all()
    globally_used_ids = (
        {qid for (qids,) in all_access_rows for qid in (qids or [])}
        | {qid for (qids,) in all_extra_rows for qid in (qids or [])}
        | (extra_exclude_ids or set())
    )
    resolved_mode: GenerationMode = "fresh" if force_new else mode
    pools = ensure_cbt_sections(
        db=db,
        subject=exam.subject,
        round_number=exam.round_number,
        aptitude_count=exam.aptitude_count,
        soft_skills_count=exam.soft_skills_count,
        subject_count=exam.subject_count,
        students_count=n_students,
        force_new=force_new,
        mode=resolved_mode,
        mix_cache_percent=mix_cache_percent,
        exclude_ids=globally_used_ids,
    )

    required = {
        "Aptitude": exam.aptitude_count * n_students,
        "Soft Skills": exam.soft_skills_count * n_students,
        "Subject": exam.subject_count * n_students,
    }
    seen_pool_ids: set[int] = set()
    for sec, req_cnt in required.items():
        deduped = []
        for q in pools.get(sec, []):
            if q.id not in seen_pool_ids:
                seen_pool_ids.add(q.id)
                deduped.append(q)
        pools[sec] = deduped[:req_cnt]
        if req_cnt > 0 and len(pools[sec]) < req_cnt:
            exam.questions_ready = False
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Pre-flight failed closed: {sec} has {len(pools[sec])} unique questions, needs {req_cnt} ({n_students} students × {req_cnt // n_students}).",
            )

    _allocate_disjoint_cbt_questions(db, exam, pools)
    exam.questions_ready = True
    return {
        "total_questions_in_pool": sum(len(v) for v in pools.values()),
        "section_pool_counts": {k: len(v) for k, v in pools.items()},
        "required_counts": required,
        "students_allocated": n_students,
        "questions_per_student": exam.aptitude_count + exam.soft_skills_count + exam.subject_count,
        "mode": resolved_mode,
    }


# --- Health ---


@app.get("/health")
@app.get("/api/health")
def health_check(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connectivity check failed.",
        )

    pools: dict[str, int] = {}
    for cat in ALL_CURRICULUM_CATEGORIES:
        sec = "Aptitude" if cat == "Aptitude" else ("Soft Skills" if cat == "Soft Skills" else "Subject")
        pools[cat] = (
            db.query(Question.id)
            .filter(
                Question.section == sec,
                Question.subject == cat,
                Question.is_ready.is_(True),
                Question.options.is_not(None),
            )
            .count()
        )
    return {
        "status": "ok",
        "service": "IDEAL TRAINING",
        "database": "connected",
        "pools": pools,
        "total_ready_questions": sum(pools.values()),
    }


# --- Auth Endpoints ---


@app.post("/api/auth/login")
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    client_ip = request.client.host if request.client else "unknown"
    _check_rate_limit(db, f"login:{client_ip}", max_calls=20, window_sec=60.0)
    ident = payload.identifier.strip()
    user = db.query(User).filter(User.role == "admin", User.name == ident).first()
    if not user:
        user = db.query(User).filter(User.role == "student", User.reg_no == ident).first()

    if not user or not user.is_registered or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials.")

    token = create_access_token(user.id, user.role, user.name, user.reg_no)
    return {"access_token": token, "token_type": "bearer", "user": _serialize_user(user)}


@app.post("/api/auth/register")
def register_student(payload: StudentRegisterRequest, request: Request, db: Session = Depends(get_db)):
    client_ip = request.client.host if request.client else "unknown"
    _check_rate_limit(db, f"register:{client_ip}", max_calls=20, window_sec=60.0)
    ok, err_msg = validate_student_password(payload.password, payload.confirm_password)
    if not ok:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err_msg)

    reg_no = payload.reg_no.strip().upper()
    name = payload.name.strip()
    branch = payload.branch.strip().upper()
    sec = payload.sec.strip().upper()

    if not reg_no or not name or not branch or not sec:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="All fields are required.")
    if branch not in {"CSE", "CSE(AIML)", "MEC", "ECE"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Branch must be one of CSE, CSE(AIML), MEC, or ECE.",
        )
    if sec not in {"A", "B", "C", "D"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Section must be one of A, B, C, or D.",
        )

    cohort_start = compute_cohort_start_year(payload.current_year)
    calculated_year = payload.current_year
    study_status = "Active"

    existing = db.query(User).filter(User.reg_no == reg_no, User.role == "student").first()
    if existing:
        if existing.is_registered:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Student already registered.")
        # Validate against imported roster
        if (
            existing.name.strip().lower() != name.lower()
            or (existing.branch or "").strip().upper() != branch
            or (existing.sec or "").strip().upper() != sec
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Details do not match the imported student roster.",
            )
        existing.joining_year = cohort_start
        existing.cohort_start_year = cohort_start
        existing.calculated_year = calculated_year
        existing.study_status = study_status
        existing.password_hash = hash_password(payload.password)
        existing.plain_password = payload.password
        existing.is_registered = True
        student = existing
    else:
        student = User(
            role="student",
            reg_no=reg_no,
            name=name,
            branch=branch,
            sec=sec,
            joining_year=cohort_start,
            cohort_start_year=cohort_start,
            calculated_year=calculated_year,
            study_status=study_status,
            password_hash=hash_password(payload.password),
            plain_password=payload.password,
            is_registered=True,
            current_unlocked_round=1,
            full_training_status=False,
        )
        db.add(student)

    db.commit()
    db.refresh(student)
    token = create_access_token(student.id, student.role, student.name, student.reg_no)
    return {"access_token": token, "token_type": "bearer", "user": _serialize_user(student)}


@app.get("/api/auth/me")
def get_me(current_user: User = Depends(get_current_user)):
    return _serialize_user(current_user)


# --- Admin Roster & Students ---


@app.post("/api/admin/roster/import")
async def import_roster_csv(
    file: UploadFile = File(...),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    raw_bytes = await file.read()
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="CSV file is empty or missing headers.")

    normalized_headers = {h.strip().lower().replace(" ", "_"): h for h in reader.fieldnames}
    reg_col = normalized_headers.get("reg_no") or normalized_headers.get("regno") or normalized_headers.get("roll_no")
    name_col = normalized_headers.get("name") or normalized_headers.get("student_name")
    branch_col = normalized_headers.get("branch") or normalized_headers.get("dept")
    sec_col = normalized_headers.get("sec") or normalized_headers.get("section")
    year_col = normalized_headers.get("year") or normalized_headers.get("current_year")

    if not all([reg_col, name_col, branch_col, sec_col]):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="CSV must include reg_no, name, branch, and sec columns.",
        )

    imported = 0
    updated = 0
    errors: list[str] = []

    for row_num, row in enumerate(reader, start=2):
        reg_no = (row.get(reg_col) or "").strip().upper()
        name = (row.get(name_col) or "").strip()
        branch = (row.get(branch_col) or "").strip().upper()
        sec = (row.get(sec_col) or "").strip().upper()
        if not reg_no or not name:
            errors.append(f"Row {row_num}: missing reg_no or name.")
            continue

        selected_year = 1
        if year_col and (row.get(year_col) or "").strip():
            try:
                selected_year = int(str(row.get(year_col)).strip())
                if not (1 <= selected_year <= 4):
                    raise ValueError("out of range")
            except ValueError:
                errors.append(f"Row {row_num}: invalid year '{row.get(year_col)}' (must be 1–4).")
                continue

        cohort_start = compute_cohort_start_year(selected_year)
        existing = db.query(User).filter(User.reg_no == reg_no, User.role == "student").first()
        if existing:
            existing.name = name
            existing.branch = branch
            existing.sec = sec
            if year_col or existing.cohort_start_year is None:
                existing.joining_year = cohort_start
                existing.cohort_start_year = cohort_start
                existing.calculated_year = selected_year
                existing.study_status = "Active"
            updated += 1
        else:
            db.add(
                User(
                    role="student",
                    reg_no=reg_no,
                    name=name,
                    branch=branch,
                    sec=sec,
                    joining_year=cohort_start,
                    cohort_start_year=cohort_start,
                    calculated_year=selected_year,
                    study_status="Active",
                    is_registered=False,
                    current_unlocked_round=1,
                    full_training_status=False,
                )
            )
            imported += 1

    db.commit()
    return {"imported": imported, "updated": updated, "errors": errors}


@app.get("/api/admin/students")
def list_students(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    students = db.query(User).filter(User.role == "student").order_by(User.reg_no.asc()).all()
    return [_serialize_user(s, include_password=True) for s in students]


@app.patch("/api/admin/students/{student_id}")
def update_student_by_admin(
    student_id: int,
    payload: AdminStudentUpdateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    student = db.query(User).filter(User.id == student_id, User.role == "student").first()
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")

    if payload.reg_no is not None:
        new_reg_no = payload.reg_no.strip().upper()
        if not new_reg_no:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Registration number cannot be empty.")
        duplicate = (
            db.query(User)
            .filter(User.reg_no == new_reg_no, User.role == "student", User.id != student_id)
            .first()
        )
        if duplicate:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Registration number already exists.")
        student.reg_no = new_reg_no
    if payload.name is not None:
        new_name = payload.name.strip()
        if not new_name:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Name cannot be empty.")
        student.name = new_name
    if payload.branch is not None:
        new_branch = payload.branch.strip().upper()
        if not new_branch:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Branch cannot be empty.")
        student.branch = new_branch
    if payload.sec is not None:
        new_sec = payload.sec.strip().upper()
        if not new_sec:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Section cannot be empty.")
        student.sec = new_sec
    if payload.new_password is not None:
        if len(payload.new_password) == 0 or len(payload.new_password) > 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password must be 1 to 8 characters.",
            )
        student.password_hash = hash_password(payload.new_password)
        student.plain_password = payload.new_password
        student.is_registered = True
    if payload.is_registered is not None:
        student.is_registered = payload.is_registered
    if payload.current_year is not None:
        cohort_start = compute_cohort_start_year(payload.current_year)
        student.joining_year = cohort_start
        student.cohort_start_year = cohort_start
        student.calculated_year = payload.current_year
        student.study_status = "Active"
    if payload.current_unlocked_round is not None:
        student.current_unlocked_round = payload.current_unlocked_round
    if payload.full_training_status is not None:
        student.full_training_status = payload.full_training_status

    db.commit()
    db.refresh(student)
    return _serialize_user(student, include_password=True)


@app.delete("/api/admin/students/{student_id}")
def delete_student_by_admin(
    student_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    student = db.query(User).filter(User.id == student_id, User.role == "student").first()
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")

    reg_no = student.reg_no
    db.query(LeaderboardSnapshot).filter(LeaderboardSnapshot.student_id == student_id).delete(synchronize_session=False)
    db.query(ExamSubmission).filter(ExamSubmission.student_id == student_id).delete(synchronize_session=False)
    db.query(ExamStudentAccess).filter(ExamStudentAccess.student_id == student_id).delete(synchronize_session=False)
    db.delete(student)
    db.commit()
    return {"deleted": True, "id": student_id, "reg_no": reg_no}


# --- Admin Exam Management ---


@app.post("/api/admin/exams")
def create_exam(
    payload: ExamCreateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    try:
        canonical_subject = normalize_technical_subject(payload.subject)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    if (payload.aptitude_count + payload.soft_skills_count + payload.subject_count) < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Exam must have at least 1 question across Aptitude, Soft Skills, or Subject.",
        )

    exam = Exam(
        title=payload.title.strip(),
        subject=canonical_subject,
        round_number=payload.round_number,
        qualification_mark=payload.qualification_mark,
        max_attempts=payload.max_attempts,
        aptitude_count=payload.aptitude_count,
        soft_skills_count=payload.soft_skills_count,
        subject_count=payload.subject_count,
        marks_per_question=payload.marks_per_question,
        duration_minutes=payload.duration_minutes,
        aptitude_cutoff=payload.aptitude_cutoff,
        soft_skills_cutoff=payload.soft_skills_cutoff,
        subject_cutoff=payload.subject_cutoff,
        is_active=True,
        questions_ready=False,
    )
    db.add(exam)
    db.flush()

    if payload.allowed_student_ids is not None:
        students = db.query(User).filter(User.role == "student", User.id.in_(payload.allowed_student_ids)).all()
    else:
        students = (
            db.query(User)
            .filter(User.role == "student", User.current_unlocked_round >= payload.round_number)
            .all()
        )

    for stu in students:
        db.add(
            ExamStudentAccess(
                exam_id=exam.id,
                student_id=stu.id,
                assigned_question_ids=[],
                attempts_used=0,
                best_score=0.0,
                is_qualified=False,
                is_allowed=True,
            )
        )

    db.commit()
    db.refresh(exam)
    return {
        "id": exam.id,
        "title": exam.title,
        "subject": exam.subject,
        "round_number": exam.round_number,
        "difficulty": ROUND_DIFFICULTY_MAP[exam.round_number],
        "qualification_mark": exam.qualification_mark,
        "max_attempts": exam.max_attempts,
        "aptitude_count": exam.aptitude_count,
        "soft_skills_count": exam.soft_skills_count,
        "subject_count": exam.subject_count,
        "marks_per_question": exam.marks_per_question,
        "duration_minutes": exam.duration_minutes,
        "aptitude_cutoff": exam.aptitude_cutoff,
        "soft_skills_cutoff": exam.soft_skills_cutoff,
        "subject_cutoff": exam.subject_cutoff,
        "is_active": exam.is_active,
        "questions_ready": exam.questions_ready,
        "allowed_students_count": len(students),
    }


def _batch_tag(exam: Exam) -> str:
    if exam.parent_exam_id:
        return f"Batch #{exam.batch_number} · Reused from Exam #{exam.parent_exam_id}"
    return f"Batch #{exam.batch_number}"


@app.get("/api/admin/exams")
def list_admin_exams(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exams = db.query(Exam).order_by(Exam.id.desc()).all()
    result = []
    for ex in exams:
        allowed_rows = (
            db.query(ExamStudentAccess)
            .filter(ExamStudentAccess.exam_id == ex.id, ExamStudentAccess.is_allowed.is_(True))
            .all()
        )
        allowed_count = len(allowed_rows)
        qualified_count = sum(1 for a in allowed_rows if a.is_qualified)
        allowed_student_ids = [a.student_id for a in allowed_rows]
        result.append(
            {
                "id": ex.id,
                "title": ex.title,
                "subject": ex.subject,
                "round_number": ex.round_number,
                "difficulty": ROUND_DIFFICULTY_MAP.get(ex.round_number, "Easy"),
                "qualification_mark": ex.qualification_mark,
                "max_attempts": ex.max_attempts,
                "aptitude_count": ex.aptitude_count,
                "soft_skills_count": ex.soft_skills_count,
                "subject_count": ex.subject_count,
                "marks_per_question": ex.marks_per_question,
                "duration_minutes": ex.duration_minutes,
                "aptitude_cutoff": ex.aptitude_cutoff,
                "soft_skills_cutoff": ex.soft_skills_cutoff,
                "subject_cutoff": ex.subject_cutoff,
                "is_active": ex.is_active,
                "is_finished": ex.is_finished,
                "questions_ready": ex.questions_ready,
                "parent_exam_id": ex.parent_exam_id,
                "batch_number": ex.batch_number,
                "batch_tag": _batch_tag(ex),
                "allowed_student_ids": allowed_student_ids,
                "allowed_students_count": allowed_count,
                "qualified_students_count": qualified_count,
                "created_at": ex.created_at.isoformat(),
            }
        )
    return result


@app.patch("/api/admin/exams/{exam_id}")
def update_exam(
    exam_id: int,
    payload: ExamUpdateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    if payload.title is not None and payload.title.strip():
        exam.title = payload.title.strip()
    if payload.subject is not None and payload.subject.strip():
        try:
            new_subj = normalize_technical_subject(payload.subject)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
        if new_subj != exam.subject:
            exam.subject = new_subj
            exam.questions_ready = False
    if payload.round_number is not None and payload.round_number != exam.round_number:
        exam.round_number = payload.round_number
        exam.questions_ready = False
    if payload.qualification_mark is not None:
        exam.qualification_mark = payload.qualification_mark
    if payload.max_attempts is not None:
        exam.max_attempts = payload.max_attempts
    for field_name in (
        "aptitude_count",
        "soft_skills_count",
        "subject_count",
        "marks_per_question",
        "duration_minutes",
        "aptitude_cutoff",
        "soft_skills_cutoff",
        "subject_cutoff",
    ):
        val = getattr(payload, field_name)
        if val is not None:
            setattr(exam, field_name, val)
    if (exam.aptitude_count + exam.soft_skills_count + exam.subject_count) < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Exam must have at least 1 question across sections.",
        )
    if payload.is_active is not None:
        if payload.is_active and not exam.is_finished and not exam.questions_ready:
            _preflight_verify_and_allocate(db, exam, force_new=False)
        exam.is_active = payload.is_active
    if payload.is_finished is not None:
        exam.is_finished = payload.is_finished
        if payload.is_finished:
            exam.is_active = False

    db.commit()
    db.refresh(exam)
    return {
        "id": exam.id,
        "title": exam.title,
        "subject": exam.subject,
        "round_number": exam.round_number,
        "qualification_mark": exam.qualification_mark,
        "max_attempts": exam.max_attempts,
        "aptitude_count": exam.aptitude_count,
        "soft_skills_count": exam.soft_skills_count,
        "subject_count": exam.subject_count,
        "marks_per_question": exam.marks_per_question,
        "duration_minutes": exam.duration_minutes,
        "aptitude_cutoff": exam.aptitude_cutoff,
        "soft_skills_cutoff": exam.soft_skills_cutoff,
        "subject_cutoff": exam.subject_cutoff,
        "is_active": exam.is_active,
        "is_finished": exam.is_finished,
        "questions_ready": exam.questions_ready,
    }


@app.delete("/api/admin/exams/{exam_id}")
def delete_exam(
    exam_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")
    db.delete(exam)
    db.flush()
    _recalculate_leaderboards(db, exam_id)
    db.commit()
    return {"deleted": True, "id": exam_id}


@app.post("/api/admin/exams/{exam_id}/finish")
def finish_exam(
    exam_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")
    exam.is_finished = True
    exam.is_active = False
    db.commit()
    return {"id": exam.id, "is_finished": True, "is_active": False}


def _matches_student_filters(
    stu: User,
    year: int | None = None,
    reg_no: str | None = None,
    branch: str | None = None,
    section: str | None = None,
) -> bool:
    if reg_no and reg_no.strip().upper() not in (stu.reg_no or "").upper():
        return False
    if branch and (stu.branch or "").strip().upper() != branch.strip().upper():
        return False
    if section and (stu.sec or "").strip().upper() != section.strip().upper():
        return False
    if year is not None:
        eff_year, _ = _resolve_student_year(stu)
        if eff_year != year:
            return False
    return True


@app.get("/api/admin/logs")
def get_admin_exam_logs(
    exam_id: int | None = Query(None),
    year: int | None = Query(None, ge=1, le=4),
    reg_no: str | None = Query(None),
    subject: str | None = Query(None),
    round_number: int | None = Query(None, ge=1, le=3),
    batch_number: int | None = Query(None, ge=1),
    branch: str | None = Query(None),
    section: str | None = Query(None),
    qualified: bool | None = Query(None),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    query = (
        db.query(ExamSubmission, Exam, User)
        .join(Exam, Exam.id == ExamSubmission.exam_id)
        .join(User, User.id == ExamSubmission.student_id)
    )
    if exam_id is not None:
        query = query.filter(ExamSubmission.exam_id == exam_id)
    if subject:
        query = query.filter(Exam.subject == subject.strip())
    if round_number is not None:
        query = query.filter(Exam.round_number == round_number)
    if batch_number is not None:
        query = query.filter(Exam.batch_number == batch_number)
    if qualified is not None:
        query = query.filter(ExamSubmission.is_qualified.is_(qualified))

    rows = query.order_by(ExamSubmission.submitted_at.desc()).all()
    return [
        {
            "submission_id": sub.id,
            "exam_id": ex.id,
            "exam_title": ex.title,
            "batch_number": ex.batch_number,
            "parent_exam_id": ex.parent_exam_id,
            "batch_tag": _batch_tag(ex),
            "subject": ex.subject,
            "round_number": ex.round_number,
            "is_finished": ex.is_finished,
            "student_id": stu.id,
            "reg_no": stu.reg_no,
            "name": stu.name,
            "branch": stu.branch,
            "sec": stu.sec,
            "calculated_year": _resolve_student_year(stu)[0],
            "current_unlocked_round": stu.current_unlocked_round,
            "attempt_number": sub.attempt_number,
            "score": sub.score,
            "aptitude_score": sub.aptitude_score,
            "soft_skills_score": sub.soft_skills_score,
            "subject_score": sub.subject_score,
            "is_qualified": sub.is_qualified,
            "submitted_at": sub.submitted_at.isoformat(),
        }
        for sub, ex, stu in rows
        if _matches_student_filters(stu, year=year, reg_no=reg_no, branch=branch, section=section)
    ]


@app.get("/api/admin/exams/{exam_id}/access")
def get_exam_access(
    exam_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    students = db.query(User).filter(User.role == "student").order_by(User.reg_no.asc()).all()
    access_map = {
        a.student_id: a
        for a in db.query(ExamStudentAccess).filter(ExamStudentAccess.exam_id == exam_id).all()
    }
    return [
        {
            "student_id": s.id,
            "reg_no": s.reg_no,
            "name": s.name,
            "branch": s.branch,
            "sec": s.sec,
            "calculated_year": _resolve_student_year(s)[0],
            "study_status": _resolve_student_year(s)[1],
            "is_registered": s.is_registered,
            "plain_password": s.plain_password,
            "current_unlocked_round": s.current_unlocked_round,
            "full_training_status": s.full_training_status,
            "is_allowed": access_map[s.id].is_allowed if s.id in access_map else False,
            "attempts_used": access_map[s.id].attempts_used if s.id in access_map else 0,
            "best_score": access_map[s.id].best_score if s.id in access_map else 0.0,
            "is_qualified": access_map[s.id].is_qualified if s.id in access_map else False,
        }
        for s in students
    ]


@app.post("/api/admin/exams/{exam_id}/access")
def update_exam_access(
    exam_id: int,
    payload: ExamAccessUpdateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    updated_ids = []
    for sid in payload.student_ids:
        stu = db.query(User).filter(User.id == sid, User.role == "student").first()
        if not stu:
            continue
        acc = (
            db.query(ExamStudentAccess)
            .filter(ExamStudentAccess.exam_id == exam_id, ExamStudentAccess.student_id == sid)
            .first()
        )
        if acc:
            acc.is_allowed = payload.is_allowed
        else:
            db.add(
                ExamStudentAccess(
                    exam_id=exam_id,
                    student_id=sid,
                    assigned_question_ids=[],
                    attempts_used=0,
                    best_score=0.0,
                    is_qualified=False,
                    is_allowed=payload.is_allowed,
                )
            )
        updated_ids.append(sid)

    if payload.is_allowed:
        # Newly granted students may need disjoint question allocation
        exam.questions_ready = False

    db.commit()
    return {"exam_id": exam_id, "updated_student_ids": updated_ids, "is_allowed": payload.is_allowed}


@app.post("/api/admin/exams/{exam_id}/prepare")
def prepare_exam_questions(
    exam_id: int,
    payload: ExamPrepareRequest = ExamPrepareRequest(),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _check_rate_limit(db, f"prepare:{admin.id}", max_calls=5, window_sec=60.0)
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    stats = _preflight_verify_and_allocate(
        db=db,
        exam=exam,
        delay_seconds=payload.delay_seconds,
        mode=payload.mode,
        mix_cache_percent=payload.mix_cache_percent,
    )
    db.commit()

    return {
        "exam_id": exam.id,
        "subject": exam.subject,
        "difficulty": ROUND_DIFFICULTY_MAP[exam.round_number],
        "questions_ready": exam.questions_ready,
        **stats,
    }


@app.post("/api/admin/exams/{exam_id}/regenerate")
def regenerate_exam_pool(
    exam_id: int,
    payload: ExamPrepareRequest = ExamPrepareRequest(),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Replace this exam's allocated pool with a fresh non-overlapping set for the same
    (Subject, Round, Section Counts) using the selected generation mode ("cache" | "fresh" | "mix"),
    while preserving previous questions in the bank.
    """
    _check_rate_limit(db, f"prepare:{admin.id}", max_calls=5, window_sec=60.0)
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")
    if exam.is_finished:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot regenerate a finished exam.")

    old_extra_ids = set(exam.extra_pool_question_ids or [])
    exam.extra_pool_question_ids = []
    stats = _preflight_verify_and_allocate(
        db=db,
        exam=exam,
        mode=payload.mode,
        mix_cache_percent=payload.mix_cache_percent,
        extra_exclude_ids=old_extra_ids,
    )
    db.commit()

    return {
        "exam_id": exam.id,
        "subject": exam.subject,
        "difficulty": ROUND_DIFFICULTY_MAP[exam.round_number],
        "questions_ready": exam.questions_ready,
        **stats,
    }


@app.post("/api/admin/exams/{exam_id}/pool/add")
def add_to_exam_pool(
    exam_id: int,
    payload: AddToPoolRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Add existing verified questions from the local PostgreSQL Question Bank OR generate
    additional fresh questions into PostgreSQL and append them to this exam's pool.
    """
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    difficulty = ROUND_DIFFICULTY_MAP[exam.round_number]
    current_extra = list(exam.extra_pool_question_ids or [])
    access_rows = db.query(ExamStudentAccess).filter(ExamStudentAccess.exam_id == exam_id).all()
    existing_in_exam = {qid for a in access_rows for qid in (a.assigned_question_ids or [])} | set(current_extra)

    added_ids: list[int] = []

    if payload.question_ids:
        picked = db.query(Question).filter(Question.id.in_(payload.question_ids), Question.is_ready.is_(True)).all()
        for q in picked:
            valid_pair = (
                q.difficulty == difficulty
                and (
                    (q.section == "Aptitude" and q.subject == "Aptitude")
                    or (q.section == "Soft Skills" and q.subject == "Soft Skills")
                    or (q.section == "Subject" and q.subject == exam.subject)
                )
            )
            if not valid_pair:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Question #{q.id} does not match exam ({exam.subject} / {difficulty}).",
                )
            if q.id not in existing_in_exam:
                existing_in_exam.add(q.id)
                current_extra.append(q.id)
                added_ids.append(q.id)

    if payload.generate_section and payload.generate_count > 0:
        _check_rate_limit(db, f"prepare:{admin.id}", max_calls=8, window_sec=60.0)
        subj = (
            "Aptitude"
            if payload.generate_section == "Aptitude"
            else ("Soft Skills" if payload.generate_section == "Soft Skills" else exam.subject)
        )
        new_qs = ensure_questions_for_section(
            db=db,
            section=payload.generate_section,
            subject=subj,
            round_number=exam.round_number,
            needed_count=payload.generate_count,
            exclude_ids=existing_in_exam,
            force_new=True,
        )
        for q in new_qs:
            if q.id not in existing_in_exam:
                existing_in_exam.add(q.id)
                current_extra.append(q.id)
                added_ids.append(q.id)

    exam.extra_pool_question_ids = current_extra
    exam.questions_ready = True
    db.commit()
    return {"exam_id": exam.id, "added_question_ids": added_ids, "extra_pool_count": len(current_extra)}


@app.post("/api/admin/exams/{exam_id}/reuse")
def reuse_exam_for_new_batch(
    exam_id: int,
    payload: ReuseExamBatchRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Reuse a Prepared exam card & pool for a new batch of students under a STRICT
    (Subject + Round) lock with zero LLM calls and zero manual form re-entry.
    """
    source = db.query(Exam).filter(Exam.id == exam_id).first()
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source exam not found.")
    if not source.questions_ready:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Source exam must be Prepared before reuse.")

    try:
        req_subj = normalize_technical_subject(payload.subject)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    if req_subj != source.subject or payload.round_number != source.round_number:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Strict reuse lock: batch must match {source.subject} Round {source.round_number}.",
        )

    root_id = source.parent_exam_id or source.id
    family_exams = db.query(Exam).filter((Exam.id == root_id) | (Exam.parent_exam_id == root_id)).all()
    family_ids = [e.id for e in family_exams]
    already_assigned_students = {
        stu_id
        for (stu_id,) in db.query(ExamStudentAccess.student_id)
        .filter(ExamStudentAccess.exam_id.in_(family_ids), ExamStudentAccess.is_allowed.is_(True))
        .all()
    }

    candidate_ids = [sid for sid in payload.student_ids if sid not in already_assigned_students]
    if not candidate_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No new unassigned students selected for this batch.",
        )

    students = (
        db.query(User)
        .filter(User.role == "student", User.id.in_(candidate_ids))
        .order_by(User.id.asc())
        .all()
    )
    if not students:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No valid students found.")

    # Collect source exam's prepared pool grouped by section (zero LLM calls)
    source_access = db.query(ExamStudentAccess).filter(ExamStudentAccess.exam_id == source.id).all()
    source_qids: list[int] = []
    seen_q: set[int] = set()
    for a in source_access:
        for qid in (a.assigned_question_ids or []):
            if qid not in seen_q:
                seen_q.add(qid)
                source_qids.append(qid)
    for qid in (source.extra_pool_question_ids or []):
        if qid not in seen_q:
            seen_q.add(qid)
            source_qids.append(qid)

    q_map = {q.id: q for q in db.query(Question).filter(Question.id.in_(source_qids)).all()} if source_qids else {}
    sec_pools: dict[str, list[int]] = {"Aptitude": [], "Soft Skills": [], "Subject": []}
    for qid in source_qids:
        q = q_map.get(qid)
        if q and q.section in sec_pools:
            sec_pools[q.section].append(qid)

    # If the new batch has more students than source pool covers disjointly,
    # pull additional ready questions from local PostgreSQL cache (zero LLM calls)
    difficulty = ROUND_DIFFICULTY_MAP[source.round_number]
    needed_by_sec = {
        "Aptitude": source.aptitude_count * len(students),
        "Soft Skills": source.soft_skills_count * len(students),
        "Subject": source.subject_count * len(students),
    }
    sec_subject = {"Aptitude": "Aptitude", "Soft Skills": "Soft Skills", "Subject": source.subject}
    for sec_name, req_total in needed_by_sec.items():
        if len(sec_pools[sec_name]) < req_total:
            extra_rows = (
                db.query(Question.id)
                .filter(
                    Question.section == sec_name,
                    Question.subject == sec_subject[sec_name],
                    Question.difficulty == difficulty,
                    Question.is_ready.is_(True),
                    ~Question.id.in_(seen_q) if seen_q else True,
                )
                .order_by(Question.id.asc())
                .limit(req_total - len(sec_pools[sec_name]))
                .all()
            )
            for (qid,) in extra_rows:
                sec_pools[sec_name].append(qid)
                seen_q.add(qid)
        if len(sec_pools[sec_name]) < req_total:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Not enough cached {sec_name} questions ({len(sec_pools[sec_name])} available, {req_total} needed) for {len(students)} batch students.",
            )

    next_batch = max((e.batch_number for e in family_exams), default=1) + 1
    new_exam = Exam(
        title=(payload.title or "").strip() or f"{source.title} (Batch #{next_batch})",
        subject=source.subject,
        round_number=source.round_number,
        qualification_mark=source.qualification_mark,
        max_attempts=source.max_attempts,
        aptitude_count=source.aptitude_count,
        soft_skills_count=source.soft_skills_count,
        subject_count=source.subject_count,
        marks_per_question=source.marks_per_question,
        duration_minutes=source.duration_minutes,
        aptitude_cutoff=source.aptitude_cutoff,
        soft_skills_cutoff=source.soft_skills_cutoff,
        subject_cutoff=source.subject_cutoff,
        is_active=True,
        is_finished=False,
        questions_ready=True,
        parent_exam_id=root_id,
        batch_number=next_batch,
        extra_pool_question_ids=[],
    )
    db.add(new_exam)
    db.flush()

    cursors = {"Aptitude": 0, "Soft Skills": 0, "Subject": 0}
    counts = {
        "Aptitude": source.aptitude_count,
        "Soft Skills": source.soft_skills_count,
        "Subject": source.subject_count,
    }
    for stu in students:
        assigned: list[int] = []
        for sec_name in ("Aptitude", "Soft Skills", "Subject"):
            cnt = counts[sec_name]
            if cnt > 0:
                c = cursors[sec_name]
                assigned.extend(sec_pools[sec_name][c : c + cnt])
                cursors[sec_name] = c + cnt
        db.add(
            ExamStudentAccess(
                exam_id=new_exam.id,
                student_id=stu.id,
                assigned_question_ids=assigned,
                attempts_used=0,
                best_score=0.0,
                is_qualified=False,
                is_allowed=True,
            )
        )

    db.commit()
    db.refresh(new_exam)
    return {
        "id": new_exam.id,
        "title": new_exam.title,
        "parent_exam_id": new_exam.parent_exam_id,
        "batch_number": new_exam.batch_number,
        "batch_tag": _batch_tag(new_exam),
        "students_allocated": len(students),
    }


@app.get("/api/admin/exams/{exam_id}/questions")
def get_exam_questions(
    exam_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    access_rows = (
        db.query(ExamStudentAccess)
        .filter(ExamStudentAccess.exam_id == exam_id, ExamStudentAccess.is_allowed.is_(True))
        .order_by(ExamStudentAccess.student_id.asc())
        .all()
    )
    assigned_ids: list[int] = []
    seen: set[int] = set()
    for acc in access_rows:
        for qid in (acc.assigned_question_ids or []):
            if qid not in seen:
                seen.add(qid)
                assigned_ids.append(qid)
    for qid in (exam.extra_pool_question_ids or []):
        if qid not in seen:
            seen.add(qid)
            assigned_ids.append(qid)

    if assigned_ids:
        q_map = {q.id: q for q in db.query(Question).filter(Question.id.in_(assigned_ids)).all()}
        qs = [q_map[qid] for qid in assigned_ids if qid in q_map]
    else:
        difficulty = ROUND_DIFFICULTY_MAP[exam.round_number]
        qs = (
            db.query(Question)
            .filter(
                Question.difficulty == difficulty,
                (
                    ((Question.section == "Aptitude") & (Question.subject == "Aptitude"))
                    | ((Question.section == "Soft Skills") & (Question.subject == "Soft Skills"))
                    | ((Question.section == "Subject") & (Question.subject == exam.subject))
                ),
            )
            .order_by(Question.section.asc(), Question.id.asc())
            .all()
        )
    return [
        {
            "id": q.id,
            "section": q.section,
            "subject": q.subject,
            "difficulty": q.difficulty,
            "title": q.title,
            "statement": q.statement,
            "options": q.options,
            "correct_answer": (q.test_cases[0].get("expected_output") if q.test_cases else None),
            "explanation": q.explanation,
            "test_cases": q.test_cases,
            "source_url": q.source_url,
            "is_ready": q.is_ready,
        }
        for q in qs
    ]


# --- Admin Cache & Question Bank Manager + Live Monitoring ---


@app.get("/api/admin/subjects")
def get_locked_subjects(_: User = Depends(require_admin)):
    return {
        "technical_subjects": list(ALLOWED_TECHNICAL_SUBJECTS),
        "all_categories": list(ALL_CURRICULUM_CATEGORIES),
    }


@app.get("/api/admin/cache/stats")
def get_cache_stats(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    all_access = db.query(ExamStudentAccess.assigned_question_ids).all()
    all_extra = db.query(Exam.extra_pool_question_ids).all()
    used_ids = {qid for (qids,) in all_access for qid in (qids or [])} | {
        qid for (qids,) in all_extra for qid in (qids or [])
    }
    offline_counts = get_offline_bank_counts()
    stats = []
    for cat in ALL_CURRICULUM_CATEGORIES:
        sec = "Aptitude" if cat == "Aptitude" else ("Soft Skills" if cat == "Soft Skills" else "Subject")
        qs = (
            db.query(Question.id, Question.difficulty)
            .filter(
                Question.section == sec,
                Question.subject == cat,
                Question.is_ready.is_(True),
                Question.options.is_not(None),
            )
            .all()
        )
        total = len(qs)
        used = sum(1 for (qid, _) in qs if qid in used_ids)
        stats.append(
            {
                "category": cat,
                "section": sec,
                "offline_bank_count": offline_counts.get(cat, 0),
                "total_cached": total,
                "used_in_exams": used,
                "fresh_available": max(0, total - used),
            }
        )
    return stats


@app.post("/api/admin/cache/seed-offline")
def seed_offline_cache(
    category: str | None = Query(None),
    round_number: int | None = Query(None, ge=1, le=3),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Sync subject-wise offline JSON question banks into PostgreSQL (zero LLM calls)."""
    try:
        res = sync_offline_bank_to_db(db=db, category=category, round_number=round_number)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return res


@app.post("/api/admin/cache/topup")
def topup_cache(
    payload: CacheTopUpRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _check_rate_limit(db, f"topup:{admin.id}", max_calls=10, window_sec=60.0)
    cat = payload.category.strip()
    if cat == "Aptitude":
        sec, subj = "Aptitude", "Aptitude"
    elif cat == "Soft Skills":
        sec, subj = "Soft Skills", "Soft Skills"
    else:
        try:
            subj = normalize_technical_subject(cat)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
        sec = "Subject"

    all_access = db.query(ExamStudentAccess.assigned_question_ids).all()
    used_ids = {qid for (qids,) in all_access for qid in (qids or [])}
    qs = ensure_questions_for_section(
        db=db,
        section=sec,
        subject=subj,
        round_number=payload.round_number,
        needed_count=payload.count,
        exclude_ids=used_ids,
        force_new=True,
    )
    return {
        "category": subj,
        "section": sec,
        "round_number": payload.round_number,
        "added_count": len(qs),
    }


def _serialize_bank_question(item: Question, used_ids: set[int]) -> dict[str, Any]:
    return {
        "id": item.id,
        "section": item.section,
        "subject": item.subject,
        "difficulty": item.difficulty,
        "title": item.title,
        "statement": item.statement,
        "options": item.options,
        "correct_answer": (item.test_cases[0].get("expected_output") if item.test_cases else None),
        "explanation": item.explanation,
        "source_url": item.source_url,
        "used_in_exams": item.id in used_ids,
        "is_ready": item.is_ready,
    }


def _build_bank_questions_query(
    db: Session,
    section: str | None,
    subject: str | None,
    difficulty: str | None,
    status_filter: str | None,
):
    all_access = db.query(ExamStudentAccess.assigned_question_ids).all()
    all_extra = db.query(Exam.extra_pool_question_ids).all()
    used_ids = {qid for (qids,) in all_access for qid in (qids or [])} | {
        qid for (qids,) in all_extra for qid in (qids or [])
    }

    q = db.query(Question)
    if section:
        q = q.filter(Question.section == section)
    if subject:
        q = q.filter(Question.subject == subject)
    if difficulty:
        q = q.filter(Question.difficulty == difficulty)
    if status_filter == "fresh" and used_ids:
        q = q.filter(~Question.id.in_(used_ids))
    elif status_filter == "used":
        if used_ids:
            q = q.filter(Question.id.in_(used_ids))
        else:
            q = q.filter(Question.id == -1)
    return q, used_ids


@app.get("/api/admin/questions")
def list_bank_questions(
    section: str | None = Query(None),
    subject: str | None = Query(None),
    difficulty: str | None = Query(None),
    only_unused: bool = Query(False),
    limit: int = Query(150, ge=1, le=2000),
    offset: int = Query(0, ge=0),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    q, used_ids = _build_bank_questions_query(
        db, section, subject, difficulty, "fresh" if only_unused else None
    )
    rows = q.order_by(Question.id.desc()).offset(offset).limit(limit).all()
    return [_serialize_bank_question(item, used_ids) for item in rows]


@app.get("/api/admin/questions/paged")
def list_bank_questions_paged(
    section: str | None = Query(None),
    subject: str | None = Query(None),
    difficulty: str | None = Query(None),
    status_filter: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    q, used_ids = _build_bank_questions_query(db, section, subject, difficulty, status_filter)
    total = q.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    rows = (
        q.order_by(Question.id.desc())
        .offset((safe_page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": [_serialize_bank_question(item, used_ids) for item in rows],
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


@app.patch("/api/admin/questions/{question_id}")
def update_bank_question(
    question_id: int,
    payload: AdminQuestionUpdateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    q = db.query(Question).filter(Question.id == question_id).first()
    if not q:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found.")
    if payload.title is not None:
        q.title = payload.title.strip()[:255]
    if payload.statement is not None:
        q.statement = payload.statement.strip()
        q.statement_hash = _statement_hash(q.statement)
    if payload.options is not None:
        opts = [o.strip() for o in payload.options]
        if len(set(opts)) != 4:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="4 distinct options required.")
        q.options = opts
    if payload.correct_answer is not None:
        ans = payload.correct_answer.strip()
        if q.options and ans not in q.options:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="correct_answer must match one of the 4 options.")
        q.test_cases = [{"input": "", "expected_output": ans}]
    if payload.explanation is not None:
        q.explanation = payload.explanation.strip()
    if payload.is_ready is not None:
        q.is_ready = payload.is_ready
    db.commit()
    return {"updated": True, "id": q.id}


@app.delete("/api/admin/questions/{question_id}")
def delete_bank_question(
    question_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    q = db.query(Question).filter(Question.id == question_id).first()
    if not q:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found.")
    db.delete(q)
    db.commit()
    return {"deleted": True, "id": question_id}


@app.post("/api/admin/questions/bulk")
def bulk_upload_questions(
    items: list[BulkQuestionItem],
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    inserted = 0
    skipped = 0
    added_questions: list[Question] = []
    for item in items:
        opts = [o.strip() for o in item.options]
        ans = item.correct_answer.strip()
        if len(set(opts)) != 4 or ans not in opts:
            skipped += 1
            continue
        if item.section == "Aptitude":
            subj = "Aptitude"
        elif item.section == "Soft Skills":
            subj = "Soft Skills"
        else:
            try:
                subj = normalize_technical_subject(item.subject)
            except ValueError:
                skipped += 1
                continue
        diff = ROUND_DIFFICULTY_MAP[item.round_number]
        stmt_hash = _statement_hash(item.statement)
        exists = (
            db.query(Question.id)
            .filter(Question.section == item.section, Question.subject == subj, Question.statement_hash == stmt_hash)
            .first()
        )
        if exists:
            skipped += 1
            continue
        q = Question(
            section=item.section,
            subject=subj,
            difficulty=diff,
            title=item.title.strip()[:255],
            statement=item.statement.strip(),
            statement_hash=stmt_hash,
            options=opts,
            explanation=item.explanation.strip(),
            test_cases=[{"input": "", "expected_output": ans}],
            source_url="admin://bulk-upload",
            is_ready=True,
        )
        db.add(q)
        added_questions.append(q)
        inserted += 1
    db.commit()
    if added_questions:
        by_pair: dict[tuple[str, str], list[Question]] = {}
        for q in added_questions:
            by_pair.setdefault((q.section, q.subject), []).append(q)
        for (sec, subj), q_list in by_pair.items():
            save_questions_to_subject_bank(sec, subj, q_list)
    return {"inserted": inserted, "skipped": skipped}


@app.get("/api/admin/exams/{exam_id}/monitor")
def monitor_exam_live(
    exam_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    rows = (
        db.query(ExamStudentAccess, User)
        .join(User, User.id == ExamStudentAccess.student_id)
        .filter(ExamStudentAccess.exam_id == exam_id)
        .order_by(ExamStudentAccess.best_score.desc(), User.reg_no.asc())
        .all()
    )

    all_qids = {qid for acc, _ in rows for qid in (acc.assigned_question_ids or [])}
    q_map = (
        {q.id: q for q in db.query(Question).filter(Question.id.in_(all_qids)).all()}
        if all_qids
        else {}
    )

    sub_stats = {
        sid: (int(cnt), float(max_sc or 0.0))
        for sid, cnt, max_sc in db.query(
            ExamSubmission.student_id,
            func.count(ExamSubmission.id),
            func.coalesce(func.max(ExamSubmission.score), 0.0),
        )
        .filter(ExamSubmission.exam_id == exam_id)
        .group_by(ExamSubmission.student_id)
        .all()
    }

    latest_subs: dict[int, ExamSubmission] = {}
    for sub in (
        db.query(ExamSubmission)
        .filter(ExamSubmission.exam_id == exam_id)
        .order_by(ExamSubmission.submitted_at.desc(), ExamSubmission.id.desc())
        .all()
    ):
        if sub.student_id not in latest_subs:
            latest_subs[sub.student_id] = sub

    def _count_section_attempts(assigned_ids: list[int], answers_map: dict[str, Any]) -> tuple[int, int, int]:
        apt_c = 0
        soft_c = 0
        subj_c = 0
        for qid in assigned_ids:
            q = q_map.get(qid)
            if not q:
                continue
            raw_ans = str((answers_map or {}).get(str(qid), "") or "").strip()
            if not raw_ans:
                continue
            if isinstance(q.options, list) and len(q.options) == 4 and raw_ans not in q.options:
                continue
            if q.section == "Aptitude":
                apt_c += 1
            elif q.section == "Soft Skills":
                soft_c += 1
            elif q.section == "Subject" and q.subject == exam.subject:
                subj_c += 1
        return apt_c, soft_c, subj_c

    out = []
    for acc, stu in rows:
        sub_cnt, sub_best = sub_stats.get(stu.id, (0, 0.0))
        completed_attempts = max(acc.attempts_used, sub_cnt)
        best_score = round(max(acc.best_score, sub_best), 2)

        eff_max = _effective_max_attempts(exam, acc)
        if not acc.is_allowed:
            live_status = "Canceled"
            apt_cnt, soft_cnt, subj_cnt = 0, 0, 0
        elif acc.last_started_at is not None and not exam.is_finished and not acc.is_qualified and completed_attempts < eff_max:
            live_status = "In Progress"
            draft_answers = (acc.draft_state or {}).get("answers", {}) if isinstance(acc.draft_state, dict) else {}
            apt_cnt, soft_cnt, subj_cnt = _count_section_attempts(acc.assigned_question_ids or [], draft_answers)
        elif completed_attempts > 0:
            live_status = "Submitted"
            latest_sub = latest_subs.get(stu.id)
            sub_answers = (latest_sub.answers or {}) if latest_sub and isinstance(latest_sub.answers, dict) else {}
            apt_cnt, soft_cnt, subj_cnt = _count_section_attempts(acc.assigned_question_ids or [], sub_answers)
        else:
            live_status = "Not Started"
            apt_cnt, soft_cnt, subj_cnt = 0, 0, 0

        out.append(
            {
                "student_id": stu.id,
                "reg_no": stu.reg_no,
                "name": stu.name,
                "branch": stu.branch,
                "sec": stu.sec,
                "is_allowed": acc.is_allowed,
                "extra_attempts": int(getattr(acc, "extra_attempts", 0) or 0),
                "live_status": live_status,
                "attempts_used": completed_attempts,
                "max_attempts": eff_max,
                "apt": apt_cnt,
                "soft": soft_cnt,
                "subj": subj_cnt,
                "best_aptitude_score": acc.best_aptitude_score,
                "best_soft_skills_score": acc.best_soft_skills_score,
                "best_subject_score": acc.best_subject_score,
                "best_score": best_score,
                "is_qualified": acc.is_qualified,
                "last_started_at": acc.last_started_at.isoformat() if acc.last_started_at else None,
            }
        )
    return {"exam_id": exam.id, "title": exam.title, "students": out}


@app.post("/api/admin/exams/{exam_id}/students/{student_id}/cancel")
def cancel_student_exam_access(
    exam_id: int,
    student_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    access = (
        db.query(ExamStudentAccess)
        .filter(ExamStudentAccess.exam_id == exam_id, ExamStudentAccess.student_id == student_id)
        .with_for_update()
        .first()
    )
    if not access:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student is not assigned to this exam.")

    access.is_allowed = False
    access.last_started_at = None
    access.draft_state = None
    db.commit()
    return {"exam_id": exam_id, "student_id": student_id, "is_allowed": False}


@app.post("/api/admin/exams/{exam_id}/students/{student_id}/grant")
def grant_student_exam_access(
    exam_id: int,
    student_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    access = (
        db.query(ExamStudentAccess)
        .filter(ExamStudentAccess.exam_id == exam_id, ExamStudentAccess.student_id == student_id)
        .with_for_update()
        .first()
    )
    if not access:
        access = ExamStudentAccess(
            exam_id=exam_id,
            student_id=student_id,
            assigned_question_ids=[],
            is_allowed=True,
        )
        db.add(access)
        db.flush()

    was_allowed = bool(access.is_allowed)
    access.is_allowed = True
    sub_count = (
        db.query(ExamSubmission)
        .filter(ExamSubmission.exam_id == exam_id, ExamSubmission.student_id == student_id)
        .count()
    )
    completed_attempts = max(access.attempts_used, sub_count)
    eff_max = _effective_max_attempts(exam, access)
    if completed_attempts >= eff_max or was_allowed:
        access.extra_attempts = int(getattr(access, "extra_attempts", 0) or 0) + 1
    db.commit()
    return {
        "exam_id": exam_id,
        "student_id": student_id,
        "is_allowed": True,
        "attempts_used": completed_attempts,
        "max_attempts": _effective_max_attempts(exam, access),
    }


# --- Student Exam Flow ---


@app.get("/api/student/exams")
def list_student_exams(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(Exam, ExamStudentAccess)
        .join(ExamStudentAccess, ExamStudentAccess.exam_id == Exam.id)
        .filter(
            ExamStudentAccess.student_id == student.id,
            ExamStudentAccess.is_allowed.is_(True),
            (Exam.is_active.is_(True) | Exam.is_finished.is_(True)),
        )
        .order_by(Exam.round_number.asc(), Exam.id.desc())
        .all()
    )
    sub_stats = {
        eid: (int(cnt), float(max_sc or 0.0))
        for eid, cnt, max_sc in db.query(
            ExamSubmission.exam_id,
            func.count(ExamSubmission.id),
            func.coalesce(func.max(ExamSubmission.score), 0.0),
        )
        .filter(ExamSubmission.student_id == student.id)
        .group_by(ExamSubmission.exam_id)
        .all()
    }
    result = []
    for ex, acc in rows:
        sub_cnt, sub_best = sub_stats.get(ex.id, (0, 0.0))
        completed_attempts = max(acc.attempts_used, sub_cnt)
        eff_max = _effective_max_attempts(ex, acc)
        best_score = round(max(acc.best_score, sub_best), 2)
        result.append(
            {
                "exam_id": ex.id,
                "title": ex.title,
                "subject": ex.subject,
                "round_number": ex.round_number,
                "difficulty": ROUND_DIFFICULTY_MAP[ex.round_number],
                "qualification_mark": ex.qualification_mark,
                "max_attempts": eff_max,
                "aptitude_count": ex.aptitude_count,
                "soft_skills_count": ex.soft_skills_count,
                "subject_count": ex.subject_count,
                "marks_per_question": ex.marks_per_question,
                "duration_minutes": ex.duration_minutes,
                "attempts_used": completed_attempts,
                "attempts_remaining": max(0, eff_max - completed_attempts),
                "best_score": best_score,
                "best_aptitude_score": acc.best_aptitude_score,
                "best_soft_skills_score": acc.best_soft_skills_score,
                "best_subject_score": acc.best_subject_score,
                "is_qualified": acc.is_qualified,
                "is_finished": ex.is_finished,
                "in_progress": acc.last_started_at is not None and not ex.is_finished and not acc.is_qualified and completed_attempts < eff_max,
                "questions_ready": ex.questions_ready,
                "is_round_unlocked": student.current_unlocked_round >= ex.round_number,
                "can_start": (
                    ex.is_active
                    and not ex.is_finished
                    and ex.questions_ready
                    and student.current_unlocked_round >= ex.round_number
                    and not acc.is_qualified
                    and completed_attempts < eff_max
                ),
            }
        )
    return result


@app.get("/api/student/exams/{exam_id}/start", response_model=StudentExamStartResponse)
def start_student_exam(
    exam_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam or exam.is_finished or not exam.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN if (exam and exam.is_finished) else status.HTTP_404_NOT_FOUND,
            detail="This exam is finished and can no longer be opened." if (exam and exam.is_finished) else "Active exam not found.",
        )
    if not exam.questions_ready:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Exam questions are not ready yet. Ask admin to prepare the exam.",
        )
    if student.current_unlocked_round < exam.round_number:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Round {exam.round_number} is locked. Qualify Round {exam.round_number - 1} first.",
        )

    access = (
        db.query(ExamStudentAccess)
        .filter(
            ExamStudentAccess.exam_id == exam_id,
            ExamStudentAccess.student_id == student.id,
            ExamStudentAccess.is_allowed.is_(True),
        )
        .with_for_update()
        .first()
    )
    if not access:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not allowed in this exam.")
    if access.is_qualified:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You have already finished and qualified this exam.")
    sub_count = (
        db.query(ExamSubmission)
        .filter(ExamSubmission.exam_id == exam_id, ExamSubmission.student_id == student.id)
        .count()
    )
    completed_attempts = max(access.attempts_used, sub_count)
    eff_max = _effective_max_attempts(exam, access)
    if completed_attempts >= eff_max:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Maximum attempts reached.")

    assigned_ids = access.assigned_question_ids or []
    if not assigned_ids:
        # Advisory lock + exam row lock to prevent concurrent start-time race conditions
        db.execute(text("SELECT pg_advisory_xact_lock(:lid)"), {"lid": 800000 + exam_id})
        db.query(Exam).filter(Exam.id == exam_id).with_for_update().first()
        all_other = (
            db.query(ExamStudentAccess)
            .filter(ExamStudentAccess.exam_id == exam_id, ExamStudentAccess.student_id != student.id)
            .all()
        )
        used_in_exam = {qid for other in all_other for qid in (other.assigned_question_ids or [])}
        other_exam_rows = (
            db.query(ExamStudentAccess.assigned_question_ids)
            .filter(ExamStudentAccess.exam_id != exam_id)
            .all()
        )
        used_in_other_exams = {qid for (qids,) in other_exam_rows for qid in (qids or [])}
        excluded_ids = used_in_exam | used_in_other_exams

        difficulty = ROUND_DIFFICULTY_MAP[exam.round_number]
        section_specs = [
            ("Aptitude", "Aptitude", exam.aptitude_count),
            ("Soft Skills", "Soft Skills", exam.soft_skills_count),
            ("Subject", exam.subject, exam.subject_count),
        ]
        new_ids: list[int] = []
        for sec_name, subj_name, cnt in section_specs:
            if cnt <= 0:
                continue
            # Query pre-populated PostgreSQL pool only (never trigger LLM generation from student routes)
            avail = (
                db.query(Question)
                .filter(
                    Question.section == sec_name,
                    Question.subject == subj_name,
                    Question.difficulty == difficulty,
                    Question.is_ready.is_(True),
                    ~Question.id.in_(excluded_ids) if excluded_ids else True,
                )
                .order_by(Question.id.asc())
                .limit(cnt)
                .all()
            )
            if len(avail) < cnt:
                avail = (
                    db.query(Question)
                    .filter(
                        Question.section == sec_name,
                        Question.subject == subj_name,
                        Question.difficulty == difficulty,
                        Question.is_ready.is_(True),
                        ~Question.id.in_(used_in_exam) if used_in_exam else True,
                    )
                    .order_by(Question.id.asc())
                    .limit(cnt)
                    .all()
                )
            if len(avail) < cnt:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Not enough disjoint {sec_name} questions in pool. Ask admin to prepare the exam.",
                )
            for q in avail:
                new_ids.append(q.id)
                used_in_exam.add(q.id)
                excluded_ids.add(q.id)
        assigned_ids = new_ids
        access.assigned_question_ids = assigned_ids

    if access.last_started_at is None:
        access.last_started_at = utc_now()
    db.commit()

    q_map = {q.id: q for q in db.query(Question).filter(Question.id.in_(assigned_ids)).all()}
    questions = [q_map[qid] for qid in assigned_ids if qid in q_map]
    return StudentExamStartResponse(
        exam_id=exam.id,
        title=exam.title,
        subject=exam.subject,
        round_number=exam.round_number,
        difficulty=ROUND_DIFFICULTY_MAP[exam.round_number],
        attempt_number=completed_attempts + 1,
        max_attempts=eff_max,
        qualification_mark=exam.qualification_mark,
        marks_per_question=exam.marks_per_question,
        duration_minutes=exam.duration_minutes,
        started_at=access.last_started_at.isoformat() if access.last_started_at else None,
        draft_state=access.draft_state,
        sections=[
            StudentSectionOut(key="Aptitude", label="Aptitude"),
            StudentSectionOut(key="Soft Skills", label="Soft Skills"),
            StudentSectionOut(key="Subject", label=exam.subject),
        ],
        questions=[
            StudentQuestionOut(
                id=q.id,
                section=q.section,
                subject=q.subject,
                difficulty=q.difficulty,
                title=q.title,
                statement=q.statement,
                options=q.options,
            )
            for q in questions
        ],
    )


@app.post("/api/student/exams/{exam_id}/progress")
def save_student_exam_progress(
    exam_id: int,
    payload: ExamProgressSaveRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam or exam.is_finished or not exam.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Exam is not active.")
    access = (
        db.query(ExamStudentAccess)
        .filter(
            ExamStudentAccess.exam_id == exam_id,
            ExamStudentAccess.student_id == student.id,
            ExamStudentAccess.is_allowed.is_(True),
        )
        .first()
    )
    if not access or access.is_qualified or access.attempts_used >= _effective_max_attempts(exam, access):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No active attempt.")
    if access.last_started_at is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Exam attempt has not been started.")

    access.draft_state = {
        "answers": payload.answers,
        "q_states": payload.q_states,
        "active_section": payload.active_section,
        "active_index": payload.active_index,
    }
    db.commit()
    return {"saved": True}


@app.post("/api/student/exams/{exam_id}/submit")
def submit_student_exam(
    exam_id: int,
    payload: ExamSubmitRequest,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam or exam.is_finished or not exam.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN if (exam and exam.is_finished) else status.HTTP_404_NOT_FOUND,
            detail="This exam is finished." if (exam and exam.is_finished) else "Active exam not found.",
        )
    if not exam.questions_ready:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Exam questions are not ready.")
    if student.current_unlocked_round < exam.round_number:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Round {exam.round_number} is locked.",
        )

    access = (
        db.query(ExamStudentAccess)
        .filter(
            ExamStudentAccess.exam_id == exam_id,
            ExamStudentAccess.student_id == student.id,
            ExamStudentAccess.is_allowed.is_(True),
        )
        .with_for_update()
        .first()
    )
    if not access:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Exam access denied.")
    eff_max = _effective_max_attempts(exam, access)
    if access.attempts_used >= eff_max:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Maximum attempts reached.")
    if not access.assigned_question_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Start the exam before submitting.")
    if access.last_started_at is not None:
        started_at = (
            access.last_started_at
            if access.last_started_at.tzinfo is not None
            else access.last_started_at.replace(tzinfo=timezone.utc)
        )
        deadline = started_at + timedelta(minutes=exam.duration_minutes, seconds=60)
        if utc_now() > deadline:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Submission deadline exceeded for this attempt.",
            )

    q_map = {
        q.id: q
        for q in db.query(Question).filter(Question.id.in_(access.assigned_question_ids)).all()
    }
    questions = [q_map[qid] for qid in access.assigned_question_ids if qid in q_map]
    cbt = evaluate_cbt_submission(questions, payload.answers, exam.marks_per_question)
    score = cbt["percentage_score"]

    section_pass = True
    if exam.aptitude_cutoff is not None and cbt["aptitude_pct"] < exam.aptitude_cutoff:
        section_pass = False
    if exam.soft_skills_cutoff is not None and cbt["soft_skills_pct"] < exam.soft_skills_cutoff:
        section_pass = False
    if exam.subject_cutoff is not None and cbt["subject_pct"] < exam.subject_cutoff:
        section_pass = False
    qualified = (score >= exam.qualification_mark) and section_pass

    access.attempts_used += 1
    access.last_started_at = None
    access.draft_state = None
    if score >= access.best_score:
        access.best_score = score
        access.best_aptitude_score = cbt["aptitude_score"]
        access.best_soft_skills_score = cbt["soft_skills_score"]
        access.best_subject_score = cbt["subject_score"]
    if qualified:
        access.is_qualified = True
        if exam.round_number == 1 and student.current_unlocked_round < 2:
            student.current_unlocked_round = 2
        elif exam.round_number == 2 and student.current_unlocked_round < 3:
            student.current_unlocked_round = 3
        elif exam.round_number == 3:
            student.current_unlocked_round = 3
            student.full_training_status = True

    submission = ExamSubmission(
        exam_id=exam.id,
        student_id=student.id,
        attempt_number=access.attempts_used,
        score=score,
        aptitude_score=cbt["aptitude_score"],
        soft_skills_score=cbt["soft_skills_score"],
        subject_score=cbt["subject_score"],
        answers=payload.answers,
        evaluation_details=cbt["details"],
        is_qualified=qualified,
    )
    db.add(submission)
    db.flush()

    _recalculate_leaderboards(db, exam.id)
    db.commit()
    db.refresh(submission)

    snap = (
        db.query(LeaderboardSnapshot)
        .filter(LeaderboardSnapshot.exam_id == exam.id, LeaderboardSnapshot.student_id == student.id)
        .first()
    )

    return {
        "submission_id": submission.id,
        "exam_id": exam.id,
        "attempt_number": submission.attempt_number,
        "attempts_remaining": max(0, eff_max - access.attempts_used),
        "score": score,
        "total_marks": cbt["total_marks"],
        "max_marks": cbt["max_marks"],
        "aptitude_score": cbt["aptitude_score"],
        "soft_skills_score": cbt["soft_skills_score"],
        "subject_score": cbt["subject_score"],
        "section_breakdown": cbt["section_breakdown"],
        "best_score": access.best_score,
        "qualification_mark": exam.qualification_mark,
        "is_qualified": qualified,
        "current_unlocked_round": student.current_unlocked_round,
        "full_training_status": student.full_training_status,
        "exam_rank": snap.rank if snap else None,
        "evaluation_details": cbt["details"],
        "submitted_at": submission.submitted_at.isoformat(),
    }


@app.get("/api/student/submissions")
def get_student_submissions(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    subs = (
        db.query(ExamSubmission, Exam)
        .join(Exam, Exam.id == ExamSubmission.exam_id)
        .join(
            ExamStudentAccess,
            (ExamStudentAccess.exam_id == Exam.id) & (ExamStudentAccess.student_id == student.id),
        )
        .filter(
            ExamSubmission.student_id == student.id,
            ExamStudentAccess.is_allowed.is_(True),
        )
        .order_by(ExamSubmission.submitted_at.desc())
        .all()
    )
    return [
        {
            "submission_id": s.id,
            "exam_id": ex.id,
            "exam_title": ex.title,
            "batch_number": ex.batch_number,
            "parent_exam_id": ex.parent_exam_id,
            "batch_tag": _batch_tag(ex),
            "subject": ex.subject,
            "round_number": ex.round_number,
            "attempt_number": s.attempt_number,
            "score": s.score,
            "aptitude_score": s.aptitude_score,
            "soft_skills_score": s.soft_skills_score,
            "subject_score": s.subject_score,
            "is_qualified": s.is_qualified,
            "submitted_at": s.submitted_at.isoformat(),
        }
        for s, ex in subs
    ]


# --- Live Leaderboard & CSV Report ---


@app.get("/api/leaderboard")
def get_leaderboard(
    exam_id: int | None = Query(None, description="Optional exam_id; omit for global leaderboard"),
    year: int | None = Query(None, ge=1, le=4),
    reg_no: str | None = Query(None),
    branch: str | None = Query(None),
    section: str | None = Query(None),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = (
        db.query(LeaderboardSnapshot, User)
        .join(User, User.id == LeaderboardSnapshot.student_id)
    )
    if exam_id is not None:
        query = query.filter(LeaderboardSnapshot.exam_id == exam_id)
    else:
        query = query.filter(LeaderboardSnapshot.exam_id.is_(None))

    rows = query.order_by(LeaderboardSnapshot.rank.asc()).all()
    return [
        {
            "rank": snap.rank,
            "student_id": stu.id,
            "reg_no": stu.reg_no,
            "name": stu.name,
            "branch": stu.branch,
            "sec": stu.sec,
            "calculated_year": _resolve_student_year(stu)[0],
            "total_score": snap.total_score,
            "rounds_qualified": snap.rounds_qualified,
            "current_unlocked_round": stu.current_unlocked_round,
            "full_training_status": snap.full_training_status,
            "updated_at": snap.updated_at.isoformat(),
        }
        for snap, stu in rows
        if _matches_student_filters(stu, year=year, reg_no=reg_no, branch=branch, section=section)
    ]


@app.get("/api/admin/analysis/top50")
def get_admin_top50_analysis(
    year: int | None = Query(None, ge=1, le=4),
    reg_no: str | None = Query(None),
    subject: str | None = Query(None),
    round_number: int | None = Query(None, ge=1, le=3),
    exam_id: int | None = Query(None),
    batch_number: int | None = Query(None, ge=1),
    branch: str | None = Query(None),
    section: str | None = Query(None),
    qualified: bool | None = Query(None),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    def top_for_round(target_round: int) -> list[dict[str, Any]]:
        if round_number is not None and round_number != target_round:
            return []
        if qualified is False:
            return []
        query = (
            db.query(
                User,
                func.max(ExamStudentAccess.best_score).label("score"),
                func.max(ExamStudentAccess.best_aptitude_score).label("apt"),
                func.max(ExamStudentAccess.best_soft_skills_score).label("soft"),
                func.max(ExamStudentAccess.best_subject_score).label("subj"),
            )
            .join(ExamStudentAccess, ExamStudentAccess.student_id == User.id)
            .join(Exam, Exam.id == ExamStudentAccess.exam_id)
            .filter(
                User.role == "student",
                Exam.round_number == target_round,
                ExamStudentAccess.is_qualified.is_(True),
            )
        )
        if subject:
            query = query.filter(Exam.subject == subject.strip())
        if exam_id is not None:
            query = query.filter(Exam.id == exam_id)
        if batch_number is not None:
            query = query.filter(Exam.batch_number == batch_number)

        rows = (
            query.group_by(User.id)
            .order_by(func.max(ExamStudentAccess.best_score).desc(), User.reg_no.asc())
            .all()
        )
        filtered = [
            (stu, score, apt, soft, subj)
            for stu, score, apt, soft, subj in rows
            if _matches_student_filters(stu, year=year, reg_no=reg_no, branch=branch, section=section)
        ][:50]
        return [
            {
                "rank": idx,
                "student_id": stu.id,
                "reg_no": stu.reg_no,
                "name": stu.name,
                "branch": stu.branch,
                "sec": stu.sec,
                "calculated_year": _resolve_student_year(stu)[0],
                "score": round(float(score or 0.0), 2),
                "aptitude_score": round(float(apt or 0.0), 2),
                "soft_skills_score": round(float(soft or 0.0), 2),
                "subject_score": round(float(subj or 0.0), 2),
                "status": f"R{target_round} Qualified",
            }
            for idx, (stu, score, apt, soft, subj) in enumerate(filtered, start=1)
        ]

    fulltime_query = (
        db.query(
            User,
            func.coalesce(func.sum(ExamStudentAccess.best_score), 0.0).label("total_score"),
            func.coalesce(func.sum(ExamStudentAccess.best_aptitude_score), 0.0).label("apt"),
            func.coalesce(func.sum(ExamStudentAccess.best_soft_skills_score), 0.0).label("soft"),
            func.coalesce(func.sum(ExamStudentAccess.best_subject_score), 0.0).label("subj"),
        )
        .outerjoin(ExamStudentAccess, ExamStudentAccess.student_id == User.id)
        .outerjoin(Exam, Exam.id == ExamStudentAccess.exam_id)
        .filter(User.role == "student", User.full_training_status.is_(True))
    )
    if qualified is False:
        fulltime_rows = []
    else:
        if subject:
            fulltime_query = fulltime_query.filter(Exam.subject == subject.strip())
        if exam_id is not None:
            fulltime_query = fulltime_query.filter(Exam.id == exam_id)
        if batch_number is not None:
            fulltime_query = fulltime_query.filter(Exam.batch_number == batch_number)
        if round_number is not None:
            fulltime_query = fulltime_query.filter(Exam.round_number == round_number)
        fulltime_rows = (
            fulltime_query.group_by(User.id)
            .order_by(
                func.coalesce(func.sum(ExamStudentAccess.best_score), 0.0).desc(),
                User.reg_no.asc(),
            )
            .all()
        )
    fulltime_filtered = [
        (stu, total_score, apt, soft, subj)
        for stu, total_score, apt, soft, subj in fulltime_rows
        if _matches_student_filters(stu, year=year, reg_no=reg_no, branch=branch, section=section)
    ][:50]
    fulltime_list = [
        {
            "rank": idx,
            "student_id": stu.id,
            "reg_no": stu.reg_no,
            "name": stu.name,
            "branch": stu.branch,
            "sec": stu.sec,
            "calculated_year": _resolve_student_year(stu)[0],
            "score": round(float(total_score or 0.0), 2),
            "aptitude_score": round(float(apt or 0.0), 2),
            "soft_skills_score": round(float(soft or 0.0), 2),
            "subject_score": round(float(subj or 0.0), 2),
            "status": "Full Time Selected",
        }
        for idx, (stu, total_score, apt, soft, subj) in enumerate(fulltime_filtered, start=1)
    ]

    return {
        "r1": top_for_round(1),
        "r2": top_for_round(2),
        "r3": top_for_round(3),
        "fulltime": fulltime_list,
    }


@app.get("/api/admin/report")
def download_global_report_csv(
    year: int | None = Query(None, ge=1, le=4),
    reg_no: str | None = Query(None),
    branch: str | None = Query(None),
    section: str | None = Query(None),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from sqlalchemy import case

    rows = (
        db.query(
            User,
            func.coalesce(func.sum(case((ExamStudentAccess.attempts_used > 0, 1), else_=0)), 0).label("attempted"),
            func.coalesce(func.sum(ExamStudentAccess.best_score), 0.0).label("total_score"),
        )
        .outerjoin(ExamStudentAccess, ExamStudentAccess.student_id == User.id)
        .filter(User.role == "student")
        .group_by(User.id)
        .order_by(User.reg_no.asc())
        .all()
    )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "reg_no",
            "name",
            "branch",
            "sec",
            "calculated_year",
            "study_status",
            "current_unlocked_round",
            "full_training_status",
            "exams_attempted",
            "total_best_score",
        ]
    )
    for stu, attempted, total_score in rows:
        if not _matches_student_filters(stu, year=year, reg_no=reg_no, branch=branch, section=section):
            continue
        eff_year, eff_status = _resolve_student_year(stu)
        eff_year, eff_status = _resolve_student_year(stu)
        writer.writerow(
            [
                stu.reg_no or "",
                stu.name,
                stu.branch or "",
                stu.sec or "",
                eff_year if eff_year is not None else "",
                eff_status,
                stu.current_unlocked_round,
                stu.full_training_status,
                int(attempted),
                round(float(total_score), 2),
            ]
        )

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="ideal_training_global_report.csv"'},
    )


@app.get("/api/admin/exams/{exam_id}/report")
def download_exam_report_csv(
    exam_id: int,
    format: str = Query("csv", pattern="^(csv|json)$"),
    year: int | None = Query(None, ge=1, le=4),
    reg_no: str | None = Query(None),
    branch: str | None = Query(None),
    section: str | None = Query(None),
    qualified: bool | None = Query(None),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam not found.")

    latest_sub_map = dict(
        db.query(ExamSubmission.student_id, func.max(ExamSubmission.submitted_at))
        .filter(ExamSubmission.exam_id == exam_id)
        .group_by(ExamSubmission.student_id)
        .all()
    )

    rows = (
        db.query(ExamStudentAccess, User)
        .join(User, User.id == ExamStudentAccess.student_id)
        .filter(ExamStudentAccess.exam_id == exam_id)
        .order_by(ExamStudentAccess.best_score.desc(), User.reg_no.asc())
        .all()
    )
    filtered_rows = [
        (acc, stu)
        for acc, stu in rows
        if _matches_student_filters(stu, year=year, reg_no=reg_no, branch=branch, section=section)
        and (qualified is None or bool(acc.is_qualified) is qualified)
    ]

    if format == "json":
        return [
            {
                "reg_no": stu.reg_no or "",
                "name": stu.name,
                "branch": stu.branch or "",
                "sec": stu.sec or "",
                "calculated_year": _resolve_student_year(stu)[0],
                "study_status": _resolve_student_year(stu)[1],
                "exam_title": exam.title,
                "subject": exam.subject,
                "round_number": exam.round_number,
                "attempts_used": acc.attempts_used,
                "max_attempts": exam.max_attempts,
                "aptitude_score": acc.best_aptitude_score,
                "soft_skills_score": acc.best_soft_skills_score,
                "subject_score": acc.best_subject_score,
                "best_score": acc.best_score,
                "qualification_mark": exam.qualification_mark,
                "is_qualified": acc.is_qualified,
                "current_unlocked_round": stu.current_unlocked_round,
                "full_training_status": stu.full_training_status,
                "latest_submitted_at": latest_sub_map[stu.id].isoformat() if latest_sub_map.get(stu.id) else None,
            }
            for acc, stu in filtered_rows
        ]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "reg_no",
            "name",
            "branch",
            "sec",
            "calculated_year",
            "study_status",
            "exam_title",
            "subject",
            "round_number",
            "attempts_used",
            "max_attempts",
            "aptitude_score",
            "soft_skills_score",
            "subject_score",
            "best_score",
            "qualification_mark",
            "is_qualified",
            "current_unlocked_round",
            "full_training_status",
            "latest_submitted_at",
        ]
    )

    for acc, stu in filtered_rows:
        eff_year, eff_status = _resolve_student_year(stu)
        latest_ts = latest_sub_map.get(stu.id)
        writer.writerow(
            [
                stu.reg_no or "",
                stu.name,
                stu.branch or "",
                stu.sec or "",
                eff_year if eff_year is not None else "",
                eff_status,
                exam.title,
                exam.subject,
                exam.round_number,
                acc.attempts_used,
                exam.max_attempts,
                acc.best_aptitude_score,
                acc.best_soft_skills_score,
                acc.best_subject_score,
                acc.best_score,
                exam.qualification_mark,
                acc.is_qualified,
                stu.current_unlocked_round,
                stu.full_training_status,
                latest_ts.isoformat() if latest_ts else "",
            ]
        )

    output.seek(0)
    filename = f"ideal_training_exam_{exam_id}_round_{exam.round_number}_report.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def serve_frontend():
        return FileResponse(
            str(FRONTEND_DIR / "index.html"),
            headers={"Cache-Control": "no-store"},
        )
