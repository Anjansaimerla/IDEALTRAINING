import hashlib
import hmac
import os
import re
import resource
import secrets
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any

import jwt

DEFAULT_DEV_SECRET = "ideal-training-dev-secret-change-in-prod"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "720"))


def _get_secret_key() -> str:
    return (os.getenv("JWT_SECRET_KEY") or "").strip() or DEFAULT_DEV_SECRET


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}${digest.hex()}"


def verify_password(plain_password: str, stored_hash: str | None) -> bool:
    if not stored_hash or "$" not in stored_hash:
        return False
    salt, expected_hex = stored_hash.split("$", 1)
    digest = hashlib.pbkdf2_hmac("sha256", plain_password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return hmac.compare_digest(digest.hex(), expected_hex)


def create_access_token(user_id: int, role: str, name: str, reg_no: str | None = None) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "role": role,
        "name": name,
        "reg_no": reg_no,
        "iat": now,
        "exp": now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, _get_secret_key(), algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    return jwt.decode(token, _get_secret_key(), algorithms=[ALGORITHM])


def get_academic_cycle_year(ref_date: date | datetime | None = None) -> int:
    """
    March-to-March academic cycle year:
      - March 1 through Dec 31 -> ref_date.year
      - Jan 1 through end of Feb -> ref_date.year - 1
    """
    dt = ref_date or date.today()
    return dt.year if dt.month >= 3 else dt.year - 1


def compute_cohort_start_year(selected_year: int, ref_date: date | datetime | None = None) -> int:
    return get_academic_cycle_year(ref_date) - (int(selected_year) - 1)


def compute_effective_year(
    cohort_start_year: int | None,
    ref_date: date | datetime | None = None,
    max_year: int = 4,
) -> tuple[int | None, str]:
    if cohort_start_year is None:
        return None, "Invalid"
    raw_year = max(1, get_academic_cycle_year(ref_date) - int(cohort_start_year) + 1)
    if raw_year > max_year:
        return None, "Graduated"
    return raw_year, "Active"


def calculate_academic_year(
    reg_no: str,
    ref_date: date | None = None,
) -> tuple[int | None, int | None, str]:
    """
    Extract joining year from the first 2 digits of reg_no (e.g. '24...' -> 2024)
    and compute study year using March-to-March academic calendar:
      - If current_month >= 3: academic_year_start = current_year
      - If current_month < 3: academic_year_start = current_year - 1
      - study_year = (academic_year_start - joining_year) + 1
    Returns (joining_year, calculated_year_or_None, study_status).
    """
    cleaned = (reg_no or "").strip()
    match = re.match(r"^(\d{2})", cleaned)
    if not match:
        return None, None, "Invalid"

    yy = int(match.group(1))
    today = ref_date or date.today()
    century = (today.year // 100) * 100
    joining_year = century + yy
    if joining_year > today.year + 1:
        joining_year -= 100

    if today.month >= 3:
        academic_year_start = today.year
    else:
        academic_year_start = today.year - 1

    raw_study_year = (academic_year_start - joining_year) + 1
    if raw_study_year < 1:
        return joining_year, None, "Invalid"
    if raw_study_year > 4:
        return joining_year, None, "Graduated"
    return joining_year, raw_study_year, "Active"


def validate_student_password(password: str, confirm_password: str) -> tuple[bool, str]:
    if not password:
        return False, "Password is required."
    if len(password) > 8:
        return False, "Password must be at most 8 characters."
    if password != confirm_password:
        return False, "Password and Confirm Password do not match."
    return True, ""


def _normalize_output(text: str) -> str:
    return "\n".join(line.strip() for line in (text or "").strip().splitlines()).strip()


def _apply_sandbox_limits() -> None:
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    except Exception:
        pass


def _run_python_against_input(code: str, stdin_data: str, timeout_sec: float = 2.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", code],
            input=stdin_data,
            text=True,
            capture_output=True,
            timeout=timeout_sec,
            env={"PATH": ""},
            preexec_fn=_apply_sandbox_limits,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "Runtime error").strip()
            return False, err[:2000]
        return True, (proc.stdout or "")[:10000]
    except subprocess.TimeoutExpired:
        return False, "Time Limit Exceeded"
    except Exception as exc:
        return False, str(exc)[:500]


def evaluate_submission(questions: list[Any], answers: dict[str, str]) -> tuple[float, list[dict[str, Any]]]:
    """
    Evaluate student answers/code against each assigned question's test_cases.
    Supports:
      1. Direct expected-output matching (if student submits output or single-line answer)
      2. Python code execution against stdin/expected_output test cases
    Returns (percentage_score_0_to_100, details_list).
    """
    if not questions:
        return 0.0, []

    total_earned = 0.0
    details: list[dict[str, Any]] = []

    for q in questions:
        qid_str = str(q.id)
        submitted = (answers.get(qid_str) or answers.get(q.title) or "").strip()
        test_cases = q.test_cases or []

        if not submitted:
            details.append(
                {
                    "question_id": q.id,
                    "title": q.title,
                    "passed_cases": 0,
                    "total_cases": len(test_cases),
                    "score": 0.0,
                    "feedback": "No submission provided.",
                }
            )
            continue

        if not test_cases:
            earned = 100.0 if len(submitted) >= 10 else 0.0
            total_earned += earned
            details.append(
                {
                    "question_id": q.id,
                    "title": q.title,
                    "passed_cases": 1 if earned > 0 else 0,
                    "total_cases": 1,
                    "score": earned,
                    "feedback": "Accepted" if earned > 0 else "Answer too short.",
                }
            )
            continue

        # Check if submission matches expected outputs directly (for non-Python / direct answers)
        first_expected = _normalize_output(str(test_cases[0].get("expected_output", "")))
        looks_like_python = any(
            kw in submitted for kw in ("def ", "print(", "input(", "import ", "sys.stdin", "for ", "while ")
        )

        passed = 0
        case_results = []
        if looks_like_python:
            for idx, tc in enumerate(test_cases):
                tc_in = str(tc.get("input", ""))
                tc_exp = _normalize_output(str(tc.get("expected_output", "")))
                ok, out = _run_python_against_input(submitted, tc_in)
                norm_out = _normalize_output(out)
                is_pass = ok and norm_out == tc_exp
                if is_pass:
                    passed += 1
                case_results.append(
                    {
                        "case": idx + 1,
                        "passed": is_pass,
                        "expected": tc_exp,
                        "actual": norm_out[:200],
                    }
                )
        else:
            norm_sub = _normalize_output(submitted)
            for idx, tc in enumerate(test_cases):
                tc_exp = _normalize_output(str(tc.get("expected_output", "")))
                is_pass = norm_sub.lower() == tc_exp.lower() or (
                    idx == 0 and norm_sub.lower() == first_expected.lower()
                )
                if is_pass:
                    passed += 1
                case_results.append(
                    {
                        "case": idx + 1,
                        "passed": is_pass,
                        "expected": tc_exp,
                        "actual": norm_sub[:200],
                    }
                )

        q_score = round((passed / len(test_cases)) * 100.0, 2)
        total_earned += q_score
        details.append(
            {
                "question_id": q.id,
                "title": q.title,
                "passed_cases": passed,
                "total_cases": len(test_cases),
                "score": q_score,
                "cases": case_results,
            }
        )

    final_score = round(total_earned / len(questions), 2)
    return final_score, details


def evaluate_cbt_submission(
    questions: list[Any],
    answers: dict[str, str],
    marks_per_question: float = 4.0,
) -> dict[str, Any]:
    """
    Evaluate 3-section CBT submission with strictly NO negative marking:
      - Correct answer (100% test cases passed) => +marks_per_question
      - Wrong or unattempted => 0.0
    Returns section-wise marks, percentages, total_marks, max_marks, overall percentage_score, and details.
    """
    if not questions:
        return {
            "aptitude_score": 0.0,
            "soft_skills_score": 0.0,
            "subject_score": 0.0,
            "aptitude_pct": 0.0,
            "soft_skills_pct": 0.0,
            "subject_pct": 0.0,
            "total_marks": 0.0,
            "max_marks": 0.0,
            "percentage_score": 0.0,
            "section_breakdown": {},
            "details": [],
        }

    _, details = evaluate_submission(questions, answers)
    detail_by_qid = {d["question_id"]: d for d in details}

    sec_stats: dict[str, dict[str, Any]] = {
        "Aptitude": {"total": 0, "attempted": 0, "correct": 0, "marks": 0.0, "max_marks": 0.0},
        "Soft Skills": {"total": 0, "attempted": 0, "correct": 0, "marks": 0.0, "max_marks": 0.0},
        "Subject": {"total": 0, "attempted": 0, "correct": 0, "marks": 0.0, "max_marks": 0.0},
    }

    for q in questions:
        sec = getattr(q, "section", "Subject") or "Subject"
        if sec not in sec_stats:
            sec = "Subject"
        ans = (answers.get(str(q.id)) or answers.get(q.title) or "").strip()
        d = detail_by_qid.get(q.id, {})
        is_correct = float(d.get("score", 0.0)) >= 100.0
        earned = float(marks_per_question) if is_correct else 0.0
        d["section"] = sec
        d["marks_awarded"] = earned

        sec_stats[sec]["total"] += 1
        sec_stats[sec]["max_marks"] += float(marks_per_question)
        if ans:
            sec_stats[sec]["attempted"] += 1
        if is_correct:
            sec_stats[sec]["correct"] += 1
            sec_stats[sec]["marks"] += earned

    apt_marks = round(sec_stats["Aptitude"]["marks"], 2)
    soft_marks = round(sec_stats["Soft Skills"]["marks"], 2)
    subj_marks = round(sec_stats["Subject"]["marks"], 2)

    apt_pct = round((apt_marks / sec_stats["Aptitude"]["max_marks"]) * 100.0, 2) if sec_stats["Aptitude"]["max_marks"] > 0 else 100.0
    soft_pct = round((soft_marks / sec_stats["Soft Skills"]["max_marks"]) * 100.0, 2) if sec_stats["Soft Skills"]["max_marks"] > 0 else 100.0
    subj_pct = round((subj_marks / sec_stats["Subject"]["max_marks"]) * 100.0, 2) if sec_stats["Subject"]["max_marks"] > 0 else 100.0

    total_marks = round(apt_marks + soft_marks + subj_marks, 2)
    max_marks = round(sum(s["max_marks"] for s in sec_stats.values()), 2)
    percentage_score = round((total_marks / max_marks) * 100.0, 2) if max_marks > 0 else 0.0

    return {
        "aptitude_score": apt_marks,
        "soft_skills_score": soft_marks,
        "subject_score": subj_marks,
        "aptitude_pct": apt_pct,
        "soft_skills_pct": soft_pct,
        "subject_pct": subj_pct,
        "total_marks": total_marks,
        "max_marks": max_marks,
        "percentage_score": percentage_score,
        "section_breakdown": {
            k: {**v, "marks": round(v["marks"], 2), "max_marks": round(v["max_marks"], 2)}
            for k, v in sec_stats.items()
        },
        "details": details,
    }
