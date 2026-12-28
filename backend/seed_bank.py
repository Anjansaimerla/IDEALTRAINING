import argparse
import logging
import os
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from backend.database import Question, SessionLocal, init_db
from backend.question_generator import (
    ALL_CURRICULUM_CATEGORIES,
    ROUND_DIFFICULTY_MAP,
    ensure_questions_for_section,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def _section_for_category(category: str) -> str:
    if category == "Aptitude":
        return "Aptitude"
    if category == "Soft Skills":
        return "Soft Skills"
    return "Subject"


def get_cache_counts(db: Session, round_number: int | None = None) -> list[dict[str, Any]]:
    rows = []
    for category in ALL_CURRICULUM_CATEGORIES:
        section = _section_for_category(category)
        q = db.query(Question).filter(
            Question.section == section,
            Question.subject == category,
            Question.is_ready.is_(True),
            Question.options.is_not(None),
        )
        if round_number is not None:
            q = q.filter(Question.difficulty == ROUND_DIFFICULTY_MAP[round_number])
        rows.append(
            {
                "category": category,
                "section": section,
                "subject": category,
                "cached_count": q.count(),
            }
        )
    return rows


def seed_all_categories(
    db: Session,
    target_per_category: int = 30,
    rounds: tuple[int, ...] = (1, 2, 3),
    offline_only: bool = False,
) -> dict[str, Any]:
    """
    Idempotently top up PostgreSQL Question cache across all 8 approved categories
    up to `target_per_category` per round using the subject-wise offline seed first,
    then the 3-tier LLM failover chain (unless offline_only=True).
    """
    summary: list[dict[str, Any]] = []
    for category in ALL_CURRICULUM_CATEGORIES:
        section = _section_for_category(category)
        for r in rounds:
            diff = ROUND_DIFFICULTY_MAP[r]
            before = (
                db.query(Question)
                .filter(
                    Question.section == section,
                    Question.subject == category,
                    Question.difficulty == diff,
                    Question.is_ready.is_(True),
                    Question.options.is_not(None),
                )
                .count()
            )
            qs = ensure_questions_for_section(
                db=db,
                section=section,
                subject=category,
                round_number=r,
                needed_count=target_per_category,
                mode="cache",
                offline_only=offline_only,
            )
            summary.append(
                {
                    "category": category,
                    "round": r,
                    "difficulty": diff,
                    "before": before,
                    "after": len(qs),
                }
            )
            logger.info(
                "Seeded %s [R%s %s]: before=%d after=%d (target=%d)",
                category,
                r,
                diff,
                before,
                len(qs),
                target_per_category,
            )
    return {"target_per_category": target_per_category, "results": summary}


def _load_dotenv() -> None:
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


def main() -> None:
    _load_dotenv()
    parser = argparse.ArgumentParser(description="Pre-seed IDEAL TRAINING PostgreSQL question cache.")
    parser.add_argument("--target", type=int, default=30, help="Target questions per category per round")
    parser.add_argument("--round", type=int, choices=[1, 2, 3], default=None, help="Seed only a specific round")
    parser.add_argument("--offline-only", action="store_true", help="Seed purely from subject-wise offline JSON banks without calling LLMs")
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        rounds = (args.round,) if args.round else (1, 2, 3)
        seed_all_categories(db, target_per_category=args.target, rounds=rounds, offline_only=args.offline_only)
    finally:
        db.close()


if __name__ == "__main__":
    main()
