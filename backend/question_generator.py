import hashlib
import json
import logging
import os
import re
import time
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database import Question

logger = logging.getLogger(__name__)

ROUND_DIFFICULTY_MAP = {
    1: "Easy",
    2: "Medium",
    3: "Hard",
}

ALLOWED_TECHNICAL_SUBJECTS: tuple[str, ...] = (
    "Python",
    "C",
    "C++",
    "Java",
    "DSA",
    "Data Analysis",
)

ALL_CURRICULUM_CATEGORIES: tuple[str, ...] = (
    "Aptitude",
    "Soft Skills",
    *ALLOWED_TECHNICAL_SUBJECTS,
)

_TECHNICAL_SUBJECT_LOOKUP: dict[str, str] = {
    "python": "Python",
    "c": "C",
    "c++": "C++",
    "cpp": "C++",
    "java": "Java",
    "dsa": "DSA",
    "data structures": "DSA",
    "data structures and algorithms": "DSA",
    "data analysis": "Data Analysis",
}

SYLLABUS_RULES: dict[str, str] = {
    "Aptitude": (
        "Quantitative aptitude (percentages, profit & loss, ratios, time-speed-distance, "
        "work & time, permutations, probability), logical reasoning, data interpretation, "
        "and verbal ability for campus placements. Never include programming problems."
    ),
    "Soft Skills": (
        "Workplace communication, teamwork, conflict resolution, professional ethics, "
        "leadership, time management, and situational judgment for campus placements. "
        "Never include coding or math puzzles."
    ),
    "Python": (
        "Python 3 syntax, built-in data structures (list, tuple, set, dict), OOP, "
        "list/dict comprehensions, generators, decorators, standard library, and exception handling. "
        "Strictly NO competitive-programming story problems."
    ),
    "C": (
        "C programming: pointers, pointer arithmetic, dynamic memory allocation (malloc/free), "
        "arrays & strings, structs/unions, bitwise operators, preprocessor macros, and undefined behavior. "
        "Strictly NO competitive-programming story problems."
    ),
    "C++": (
        "Modern C++: OOP, STL containers & iterators, references vs pointers, templates, "
        "RAII & smart pointers (unique_ptr/shared_ptr), and virtual/runtime polymorphism. "
        "Strictly NO competitive-programming story problems."
    ),
    "Java": (
        "Java: JVM/JDK architecture, OOP, Collections framework (List, Set, Map, ConcurrentHashMap), "
        "exception handling, multithreading/synchronization, and Java 8+ streams & lambdas. "
        "Strictly NO competitive-programming story problems."
    ),
    "DSA": (
        "Data Structures & Algorithms: arrays, linked lists, stacks, queues, trees, BSTs, heaps, "
        "graphs, sorting/searching, recursion/DP, and time & space complexity analysis (Big-O)."
    ),
    "Data Analysis": (
        "Data Analysis: SQL queries/joins/aggregations/window functions, pandas & NumPy manipulation, "
        "descriptive statistics (mean/median/variance), probability, data cleaning, and chart interpretation. "
        "Strictly NO competitive-programming story problems."
    ),
}

MAX_BATCH_SIZE = 12
MAX_GENERATION_ROUNDS = 6
REQUEST_TIMEOUT_SEC = 20.0


def normalize_technical_subject(subject: str) -> str:
    key = re.sub(r"\s+", " ", (subject or "").strip().lower())
    if key in _TECHNICAL_SUBJECT_LOOKUP:
        return _TECHNICAL_SUBJECT_LOOKUP[key]
    raise ValueError(
        f"Unsupported subject '{subject}'. Allowed subjects: {', '.join(ALLOWED_TECHNICAL_SUBJECTS)}"
    )


class GeneratedMCQ(BaseModel):
    title: str = Field(..., min_length=3, max_length=250)
    statement: str = Field(..., min_length=15)
    options: list[str] = Field(..., min_length=4, max_length=4)
    explanation: str = Field(..., min_length=10)
    correct_answer: str = Field(..., min_length=1)


class MCQBatch(BaseModel):
    questions: list[GeneratedMCQ]


def _normalize_statement(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _statement_hash(text: str) -> str:
    return hashlib.sha256(_normalize_statement(text).encode("utf-8")).hexdigest()


def _build_prompt(
    section: str,
    subject: str,
    difficulty: str,
    count: int,
    avoid_titles: list[str],
) -> str:
    if section == "Aptitude":
        scope_desc = SYLLABUS_RULES["Aptitude"]
    elif section == "Soft Skills":
        scope_desc = SYLLABUS_RULES["Soft Skills"]
    else:
        scope_desc = SYLLABUS_RULES.get(
            subject,
            f"Technical campus placement MCQs strictly scoped to '{subject}'.",
        )

    avoid_block = ""
    if avoid_titles:
        sample = avoid_titles[-40:]
        avoid_block = "Avoid duplicating these existing question titles:\n- " + "\n- ".join(sample) + "\n\n"

    return (
        f"Generate exactly {count} unique, university-level ({difficulty}) multiple-choice questions.\n"
        f"Section: {section}\n"
        f"Subject: {subject}\n"
        f"Scope: {scope_desc}\n\n"
        f"{avoid_block}"
        "Strict rules:\n"
        "1. Each question must have a concise unique 'title', a clear 'statement', and exactly 4 distinct 'options'.\n"
        "2. Solve the problem step-by-step in 'explanation' FIRST, then set 'correct_answer' to match one of the 4 'options' verbatim.\n"
        "3. Return ONLY valid JSON matching the schema: {\"questions\": [{\"title\": ..., \"statement\": ..., \"options\": [\"...\", \"...\", \"...\", \"...\"], \"explanation\": ..., \"correct_answer\": ...}]}.\n"
    )


def _extract_json_payload(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return json.loads(text)


def _call_gemini(prompt: str) -> MCQBatch:
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=int(REQUEST_TIMEOUT_SEC * 1000)),
    )
    models = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-2.5-flash-lite"]
    last_err_type = "UnknownError"

    for model_name in models:
        for attempt in range(2):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=MCQBatch,
                        temperature=0.4,
                    ),
                )
                if getattr(resp, "parsed", None) is not None:
                    return MCQBatch.model_validate(resp.parsed)
                return MCQBatch.model_validate(_extract_json_payload(resp.text or ""))
            except Exception as exc:
                last_err_type = type(exc).__name__
                msg = str(exc).lower()
                if "429" in msg or "quota" in msg or "rate" in msg:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                break
    raise RuntimeError(f"Gemini provider error ({last_err_type})")


def _call_groq(prompt: str) -> MCQBatch:
    api_key = (os.getenv("GROQ_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured.")

    from groq import Groq

    client = Groq(api_key=api_key, timeout=REQUEST_TIMEOUT_SEC)
    models = ["openai/gpt-oss-20b", "qwen/qwen3.8-27b", "llama-3.1-8b-instant"]
    last_err_type = "UnknownError"

    for model_name in models:
        for attempt in range(2):
            try:
                completion = client.chat.completions.create(
                    model=model_name,
                    messages=[
                        {"role": "system", "content": "You are a precise placement exam question author. Output strict JSON only."},
                        {"role": "user", "content": prompt},
                    ],
                    response_format={"type": "json_object"},
                    temperature=0.4,
                )
                content = completion.choices[0].message.content or ""
                return MCQBatch.model_validate(_extract_json_payload(content))
            except Exception as exc:
                last_err_type = type(exc).__name__
                msg = str(exc).lower()
                if "429" in msg or "rate" in msg:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                break
    raise RuntimeError(f"Groq provider error ({last_err_type})")


def _call_openrouter(prompt: str) -> MCQBatch:
    api_key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not configured.")

    from openai import OpenAI

    client = OpenAI(
        api_key=api_key,
        base_url="https://openrouter.ai/api/v1",
        timeout=REQUEST_TIMEOUT_SEC,
    )
    last_err_type = "UnknownError"

    for attempt in range(2):
        try:
            completion = client.chat.completions.create(
                model="openrouter/free",
                messages=[
                    {"role": "system", "content": "You are a precise placement exam question author. Output strict JSON only."},
                    {"role": "user", "content": prompt},
                ],
                response_format={"type": "json_object"},
                temperature=0.4,
            )
            content = completion.choices[0].message.content or ""
            return MCQBatch.model_validate(_extract_json_payload(content))
        except Exception as exc:
            last_err_type = type(exc).__name__
            msg = str(exc).lower()
            if "429" in msg or "rate" in msg:
                time.sleep(1.0 * (attempt + 1))
                continue
            break
    raise RuntimeError(f"OpenRouter provider error ({last_err_type})")


def _generate_mcq_batch_with_failover(
    section: str,
    subject: str,
    difficulty: str,
    count: int,
    avoid_titles: list[str],
) -> list[GeneratedMCQ]:
    prompt = _build_prompt(section, subject, difficulty, count, avoid_titles)
    providers = [
        ("Gemini", _call_gemini),
        ("Groq", _call_groq),
        ("OpenRouter", _call_openrouter),
    ]
    errors: list[str] = []
    for name, fn in providers:
        try:
            batch = fn(prompt)
            if batch.questions:
                return batch.questions
        except Exception as exc:
            logger.warning("%s provider failed for %s/%s: %s", name, section, subject, exc)
            errors.append(f"{name}: {exc}")

    logger.error("All LLM providers failed for %s/%s: %s", section, subject, " | ".join(errors))
    return []


def _validate_and_clean_mcq(
    mcq: GeneratedMCQ,
    existing_titles: set[str],
    existing_norm_stmts: set[str],
) -> tuple[str, str, list[str], str, str] | None:
    title = re.sub(r"\s+", " ", mcq.title.strip())[:255]
    statement = re.sub(r"\s+", " ", mcq.statement.strip())
    explanation = mcq.explanation.strip()
    options = [re.sub(r"\s+", " ", o.strip()) for o in mcq.options if o and o.strip()]
    correct = re.sub(r"\s+", " ", mcq.correct_answer.strip())

    if not title or len(statement) < 15 or len(options) != 4:
        return None
    if len(set(options)) != 4:
        return None
    if correct not in options:
        # Case-insensitive fallback match to canonical option string
        matched = next((opt for opt in options if opt.lower() == correct.lower()), None)
        if not matched:
            return None
        correct = matched

    norm_stmt = _normalize_statement(statement)
    if title in existing_titles or norm_stmt in existing_norm_stmts:
        return None

    return title, statement, options, explanation, correct


def ensure_questions_for_section(
    db: Session,
    section: str,
    subject: str,
    round_number: int,
    needed_count: int = 10,
    exclude_ids: set[int] | None = None,
    force_new: bool = False,
    **_ignored: Any,
) -> list[Question]:
    """
    PostgreSQL cache-first MCQ acquisition with 3-tier zero-cost LLM failover
    (Gemini -> Groq -> OpenRouter). Generates only the shortfall in batches of up to 12.
    """
    if needed_count <= 0:
        return []

    difficulty = ROUND_DIFFICULTY_MAP.get(round_number, "Easy")
    if section == "Aptitude":
        clean_subject = "Aptitude"
    elif section == "Soft Skills":
        clean_subject = "Soft Skills"
    else:
        clean_subject = normalize_technical_subject(subject)
    excluded = exclude_ids or set()

    # Multi-worker PostgreSQL advisory lock per (section, subject, round)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        lock_key = 820000 + (abs(hash(f"{section}:{clean_subject}:{round_number}")) % 50000)
        db.execute(text("SELECT pg_advisory_xact_lock(:lid)"), {"lid": lock_key})

    existing = (
        db.query(Question)
        .filter(
            Question.section == section,
            Question.subject == clean_subject,
            Question.difficulty == difficulty,
            Question.is_ready.is_(True),
            Question.options.is_not(None),
        )
        .order_by(Question.id.asc())
        .all()
    )

    available_existing = [q for q in existing if q.id not in excluded]
    if not force_new and len(available_existing) >= needed_count:
        return available_existing[:needed_count]

    shortfall = needed_count if force_new else (needed_count - len(available_existing))
    existing_titles = {q.title for q in existing}
    existing_norm_stmts = {_normalize_statement(q.statement) for q in existing}
    avoid_titles = list(existing_titles)

    added: list[Question] = []
    max_rounds = min(MAX_GENERATION_ROUNDS, max(2, (shortfall // MAX_BATCH_SIZE) + 2))
    rounds_done = 0

    while len(added) < shortfall and rounds_done < max_rounds:
        rounds_done += 1
        batch_req = min(MAX_BATCH_SIZE, shortfall - len(added))
        generated = _generate_mcq_batch_with_failover(
            section=section,
            subject=clean_subject,
            difficulty=difficulty,
            count=batch_req,
            avoid_titles=avoid_titles,
        )
        if not generated:
            break

        for mcq in generated:
            if len(added) >= shortfall:
                break
            validated = _validate_and_clean_mcq(mcq, existing_titles, existing_norm_stmts)
            if not validated:
                continue
            title, statement, options, explanation, correct = validated
            stmt_hash = _statement_hash(statement)
            existing_titles.add(title)
            existing_norm_stmts.add(_normalize_statement(statement))
            avoid_titles.append(title)

            q = Question(
                section=section,
                subject=clean_subject,
                difficulty=difficulty,
                title=title,
                statement=statement,
                statement_hash=stmt_hash,
                options=options,
                explanation=explanation,
                test_cases=[{"input": "", "expected_output": correct}],
                source_url=f"llm://{section.lower().replace(' ', '-')}/{difficulty.lower()}",
                is_ready=True,
            )
            try:
                with db.begin_nested():
                    db.add(q)
                    db.flush()
                added.append(q)
            except IntegrityError:
                logger.info("Duplicate statement skipped by DB constraint for %s/%s", section, clean_subject)

    if added:
        db.commit()
        for q in added:
            db.refresh(q)

    if force_new:
        return added[:needed_count]
    combined = available_existing + added
    return combined[:needed_count]


def ensure_cbt_sections(
    db: Session,
    subject: str,
    round_number: int,
    aptitude_count: int,
    soft_skills_count: int,
    subject_count: int,
    students_count: int,
    force_new: bool = False,
    exclude_ids: set[int] | None = None,
    **_ignored: Any,
) -> dict[str, list[Question]]:
    """Ensure disjoint-ready question pools exist in PostgreSQL for all 3 CBT sections."""
    n = max(1, students_count)
    return {
        "Aptitude": ensure_questions_for_section(
            db=db,
            section="Aptitude",
            subject="Aptitude",
            round_number=round_number,
            needed_count=aptitude_count * n,
            exclude_ids=exclude_ids,
            force_new=force_new,
        )
        if aptitude_count > 0
        else [],
        "Soft Skills": ensure_questions_for_section(
            db=db,
            section="Soft Skills",
            subject="Soft Skills",
            round_number=round_number,
            needed_count=soft_skills_count * n,
            exclude_ids=exclude_ids,
            force_new=force_new,
        )
        if soft_skills_count > 0
        else [],
        "Subject": ensure_questions_for_section(
            db=db,
            section="Subject",
            subject=subject,
            round_number=round_number,
            needed_count=subject_count * n,
            exclude_ids=exclude_ids,
            force_new=force_new,
        )
        if subject_count > 0
        else [],
    }
