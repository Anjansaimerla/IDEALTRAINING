import os
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    inspect,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Session, relationship, sessionmaker

from backend.utils import compute_cohort_start_year, hash_password

RAW_DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:5432/ideal_training",
)
if RAW_DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = RAW_DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
else:
    DATABASE_URL = RAW_DATABASE_URL

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=20,
    max_overflow=30,
    pool_timeout=30,
    pool_recycle=1800,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    role = Column(String(20), nullable=False, default="student", index=True)
    reg_no = Column(String(50), unique=True, nullable=True, index=True)
    name = Column(String(120), nullable=False, index=True)
    branch = Column(String(50), nullable=True)
    sec = Column(String(20), nullable=True)
    joining_year = Column(Integer, nullable=True)
    cohort_start_year = Column(Integer, nullable=True)
    calculated_year = Column(Integer, nullable=True)
    study_status = Column(String(30), nullable=False, default="Active")
    password_hash = Column(String(255), nullable=True)
    plain_password = Column(String(20), nullable=True)
    is_registered = Column(Boolean, nullable=False, default=False)
    current_unlocked_round = Column(Integer, nullable=False, default=1)
    full_training_status = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    exam_accesses = relationship("ExamStudentAccess", back_populates="student", cascade="all, delete-orphan")
    submissions = relationship("ExamSubmission", back_populates="student", cascade="all, delete-orphan")


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (
        UniqueConstraint("section", "subject", "difficulty", "title", name="uq_question_sec_subj_diff_title"),
    )

    id = Column(Integer, primary_key=True, index=True)
    section = Column(String(40), nullable=False, default="Subject", index=True)
    subject = Column(String(100), nullable=False, index=True)
    difficulty = Column(String(20), nullable=False, index=True)
    title = Column(String(255), nullable=False)
    statement = Column(Text, nullable=False)
    statement_hash = Column(String(64), nullable=True, index=True)
    options = Column(JSON, nullable=True)
    explanation = Column(Text, nullable=True)
    test_cases = Column(JSON, nullable=False, default=list)
    source_url = Column(String(500), nullable=True)
    is_ready = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class Exam(Base):
    __tablename__ = "exams"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    subject = Column(String(100), nullable=False, index=True)
    round_number = Column(Integer, nullable=False, index=True)
    qualification_mark = Column(Float, nullable=False, default=60.0)
    max_attempts = Column(Integer, nullable=False, default=1)
    aptitude_count = Column(Integer, nullable=False, default=2)
    soft_skills_count = Column(Integer, nullable=False, default=2)
    subject_count = Column(Integer, nullable=False, default=2)
    marks_per_question = Column(Float, nullable=False, default=4.0)
    duration_minutes = Column(Integer, nullable=False, default=30)
    aptitude_cutoff = Column(Float, nullable=True)
    soft_skills_cutoff = Column(Float, nullable=True)
    subject_cutoff = Column(Float, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    is_finished = Column(Boolean, nullable=False, default=False)
    questions_ready = Column(Boolean, nullable=False, default=False)
    parent_exam_id = Column(Integer, ForeignKey("exams.id", ondelete="SET NULL"), nullable=True, index=True)
    batch_number = Column(Integer, nullable=False, default=1)
    extra_pool_question_ids = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    student_accesses = relationship("ExamStudentAccess", back_populates="exam", cascade="all, delete-orphan")
    submissions = relationship("ExamSubmission", back_populates="exam", cascade="all, delete-orphan")


class ExamStudentAccess(Base):
    __tablename__ = "exam_student_access"
    __table_args__ = (
        UniqueConstraint("exam_id", "student_id", name="uq_exam_student"),
    )

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    assigned_question_ids = Column(JSON, nullable=False, default=list)
    attempts_used = Column(Integer, nullable=False, default=0)
    best_score = Column(Float, nullable=False, default=0.0)
    best_aptitude_score = Column(Float, nullable=False, default=0.0)
    best_soft_skills_score = Column(Float, nullable=False, default=0.0)
    best_subject_score = Column(Float, nullable=False, default=0.0)
    is_qualified = Column(Boolean, nullable=False, default=False)
    is_allowed = Column(Boolean, nullable=False, default=True)
    extra_attempts = Column(Integer, nullable=False, default=0)
    last_started_at = Column(DateTime(timezone=True), nullable=True)
    draft_state = Column(JSON, nullable=True)

    exam = relationship("Exam", back_populates="student_accesses")
    student = relationship("User", back_populates="exam_accesses")


class ExamSubmission(Base):
    __tablename__ = "exam_submissions"

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    attempt_number = Column(Integer, nullable=False)
    score = Column(Float, nullable=False)
    aptitude_score = Column(Float, nullable=False, default=0.0)
    soft_skills_score = Column(Float, nullable=False, default=0.0)
    subject_score = Column(Float, nullable=False, default=0.0)
    answers = Column(JSON, nullable=False, default=dict)
    evaluation_details = Column(JSON, nullable=False, default=list)
    is_qualified = Column(Boolean, nullable=False, default=False)
    submitted_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    exam = relationship("Exam", back_populates="submissions")
    student = relationship("User", back_populates="submissions")


class LeaderboardSnapshot(Base):
    __tablename__ = "leaderboard_snapshots"
    __table_args__ = (
        UniqueConstraint("exam_id", "student_id", name="uq_leaderboard_exam_student"),
    )

    id = Column(Integer, primary_key=True, index=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=True, index=True)
    student_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    rank = Column(Integer, nullable=False, index=True)
    total_score = Column(Float, nullable=False, default=0.0)
    rounds_qualified = Column(Integer, nullable=False, default=0)
    full_training_status = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    student = relationship("User")


class RateLimitEntry(Base):
    __tablename__ = "rate_limits"

    key = Column(String(150), primary_key=True)
    window_start = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    count = Column(Integer, nullable=False, default=1)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def seed_admin(db: Session) -> None:
    admin_username = (os.getenv("ADMIN_DEFAULT_USERNAME") or "admin@ideal.edu.in").strip()
    default_pw = (os.getenv("ADMIN_DEFAULT_PASSWORD") or "admin@ideal123").strip()
    existing_admin = db.query(User).filter(User.role == "admin").first()
    if existing_admin:
        existing_admin.name = admin_username
        existing_admin.password_hash = hash_password(default_pw)
        db.commit()
    else:
        admin_user = User(
            role="admin",
            reg_no=None,
            name=admin_username,
            branch=None,
            sec=None,
            joining_year=None,
            calculated_year=None,
            study_status="Admin",
            password_hash=hash_password(default_pw),
            is_registered=True,
            current_unlocked_round=3,
            full_training_status=True,
        )
        db.add(admin_user)
        db.commit()


def init_db() -> None:
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as lock_conn:
        lock_conn.execute(text("SELECT pg_advisory_lock(847291)"))
        try:
            Base.metadata.create_all(bind=engine)
            insp = inspect(engine)
            existing_cols: dict[str, set[str]] = {
                tbl: {col["name"] for col in insp.get_columns(tbl)}
                for tbl in ("exams", "users", "questions", "exam_student_access", "exam_submissions")
                if insp.has_table(tbl)
            }

            column_migrations: list[tuple[str, str, str]] = [
                ("exams", "is_finished", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS is_finished BOOLEAN NOT NULL DEFAULT FALSE"),
                ("users", "plain_password", "ALTER TABLE users ADD COLUMN IF NOT EXISTS plain_password VARCHAR(20)"),
                ("users", "cohort_start_year", "ALTER TABLE users ADD COLUMN IF NOT EXISTS cohort_start_year INTEGER"),
                ("questions", "section", "ALTER TABLE questions ADD COLUMN IF NOT EXISTS section VARCHAR(40) NOT NULL DEFAULT 'Subject'"),
                ("questions", "statement_hash", "ALTER TABLE questions ADD COLUMN IF NOT EXISTS statement_hash VARCHAR(64)"),
                ("questions", "options", "ALTER TABLE questions ADD COLUMN IF NOT EXISTS options JSON"),
                ("questions", "explanation", "ALTER TABLE questions ADD COLUMN IF NOT EXISTS explanation TEXT"),
                ("exam_student_access", "last_started_at", "ALTER TABLE exam_student_access ADD COLUMN IF NOT EXISTS last_started_at TIMESTAMPTZ"),
                ("exam_student_access", "extra_attempts", "ALTER TABLE exam_student_access ADD COLUMN IF NOT EXISTS extra_attempts INTEGER NOT NULL DEFAULT 0"),
                ("exam_student_access", "draft_state", "ALTER TABLE exam_student_access ADD COLUMN IF NOT EXISTS draft_state JSON"),
                ("exams", "parent_exam_id", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS parent_exam_id INTEGER REFERENCES exams(id) ON DELETE SET NULL"),
                ("exams", "batch_number", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS batch_number INTEGER NOT NULL DEFAULT 1"),
                ("exams", "extra_pool_question_ids", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS extra_pool_question_ids JSON NOT NULL DEFAULT '[]'"),
                ("exams", "aptitude_count", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS aptitude_count INTEGER NOT NULL DEFAULT 2"),
                ("exams", "soft_skills_count", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS soft_skills_count INTEGER NOT NULL DEFAULT 2"),
                ("exams", "subject_count", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS subject_count INTEGER NOT NULL DEFAULT 2"),
                ("exams", "marks_per_question", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS marks_per_question DOUBLE PRECISION NOT NULL DEFAULT 4.0"),
                ("exams", "duration_minutes", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS duration_minutes INTEGER NOT NULL DEFAULT 30"),
                ("exams", "aptitude_cutoff", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS aptitude_cutoff DOUBLE PRECISION"),
                ("exams", "soft_skills_cutoff", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS soft_skills_cutoff DOUBLE PRECISION"),
                ("exams", "subject_cutoff", "ALTER TABLE exams ADD COLUMN IF NOT EXISTS subject_cutoff DOUBLE PRECISION"),
                ("exam_student_access", "best_aptitude_score", "ALTER TABLE exam_student_access ADD COLUMN IF NOT EXISTS best_aptitude_score DOUBLE PRECISION NOT NULL DEFAULT 0.0"),
                ("exam_student_access", "best_soft_skills_score", "ALTER TABLE exam_student_access ADD COLUMN IF NOT EXISTS best_soft_skills_score DOUBLE PRECISION NOT NULL DEFAULT 0.0"),
                ("exam_student_access", "best_subject_score", "ALTER TABLE exam_student_access ADD COLUMN IF NOT EXISTS best_subject_score DOUBLE PRECISION NOT NULL DEFAULT 0.0"),
                ("exam_submissions", "aptitude_score", "ALTER TABLE exam_submissions ADD COLUMN IF NOT EXISTS aptitude_score DOUBLE PRECISION NOT NULL DEFAULT 0.0"),
                ("exam_submissions", "soft_skills_score", "ALTER TABLE exam_submissions ADD COLUMN IF NOT EXISTS soft_skills_score DOUBLE PRECISION NOT NULL DEFAULT 0.0"),
                ("exam_submissions", "subject_score", "ALTER TABLE exam_submissions ADD COLUMN IF NOT EXISTS subject_score DOUBLE PRECISION NOT NULL DEFAULT 0.0"),
            ]

            for tbl, col, ddl in column_migrations:
                if col not in existing_cols.get(tbl, set()):
                    with engine.begin() as conn:
                        conn.execute(text(ddl))

            if insp.has_table("questions"):
                q_uqs = {uc.get("name") for uc in insp.get_unique_constraints("questions")}
                if "uq_question_subject_diff_title" in q_uqs:
                    with engine.begin() as conn:
                        conn.execute(text("ALTER TABLE questions DROP CONSTRAINT IF EXISTS uq_question_subject_diff_title"))
                q_idxs = {idx.get("name") for idx in insp.get_indexes("questions")}
                if "uq_question_sec_subj_stmt_hash" not in q_idxs:
                    with engine.begin() as conn:
                        conn.execute(
                            text(
                                "CREATE UNIQUE INDEX IF NOT EXISTS uq_question_sec_subj_stmt_hash "
                                "ON questions (section, subject, statement_hash) WHERE statement_hash IS NOT NULL"
                            )
                        )

            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE exam_student_access SET draft_state = NULL "
                        "WHERE last_started_at IS NULL AND draft_state IS NOT NULL"
                    )
                )
                conn.execute(text("UPDATE questions SET is_ready = FALSE WHERE options IS NULL AND is_ready IS TRUE"))
            db = SessionLocal()
            try:
                seed_admin(db)
                legacy_students = (
                    db.query(User)
                    .filter(User.role == "student", User.cohort_start_year.is_(None))
                    .all()
                )
                if legacy_students:
                    for stu in legacy_students:
                        yr = stu.calculated_year
                        if yr is None:
                            yr = 5 if stu.study_status == "Graduated" else 1
                        ref_dt = stu.created_at or utc_now()
                        stu.cohort_start_year = compute_cohort_start_year(int(yr), ref_dt)
                    db.commit()
                from backend.question_generator import sync_offline_bank_to_db
                sync_offline_bank_to_db(db)
            finally:
                db.close()
        finally:
            lock_conn.execute(text("SELECT pg_advisory_unlock(847291)"))
