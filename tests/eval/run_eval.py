"""이슈 #5 평가 세트 실행 스크립트.

사용법:
  uv run python tests/eval/run_eval.py --dry-run
  uv run python tests/eval/run_eval.py --output tests/eval/results/latest.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.features.recommendations.schemas import Book

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_CASES = Path(__file__).resolve().parent / "cases.json"
_DEFAULT_BOOKS = Path(__file__).resolve().parent / "fixtures" / "books.json"
_DEFAULT_OUTPUT = Path(__file__).resolve().parent / "results" / "latest.json"


def _ensure_repo_root() -> None:
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))


def filter_books_for_page_range(books: list[Book], page_range: str) -> list[Book]:
    """설계 문서 3단계 쪽수 필터 규칙에 따라 후보를 거른다."""
    if page_range == "any":
        return list(books)
    if page_range == "0-200":
        return [b for b in books if b.pages is not None and b.pages <= 200]
    if page_range == "201-350":
        return [b for b in books if b.pages is not None and 201 <= b.pages <= 350]
    if page_range == "351+":
        return [b for b in books if b.pages is not None and b.pages >= 351]
    raise ValueError(f"Unsupported page_range: {page_range}")


def _char_ngram_vector(text: str, dims: int = 64) -> list[float]:
    vec = [0.0] * dims
    compact = "".join(text.split())
    if not compact:
        vec[0] = 1.0
        return vec
    for i in range(len(compact)):
        gram = compact[i : i + 2]
        bucket = sum(ord(ch) * (idx + 1) for idx, ch in enumerate(gram)) % dims
        vec[bucket] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


async def _dry_run_embed(texts: list[str], **kwargs: Any) -> list[list[float]]:
    return [_char_ngram_vector(text) for text in texts]


async def _dry_run_chat_json(
    system_prompt: str,
    user_prompt: str,
    **kwargs: Any,
) -> dict[str, Any]:
    payload = json.loads(user_prompt)
    reasons = []
    for book in payload.get("books", []):
        title = str(book.get("title", "")).strip()
        intro = str(book.get("intro") or "").strip()
        snippet = intro.split(".")[0][:45].strip()
        if snippet:
            text = (
                f"현재 고민과 맞닿아 있는 {title}의 핵심 내용({snippet})이 "
                "생각 정리에 도움이 됩니다."
            )
        else:
            text = f"고민의 방향을 차분히 정리할 때 {title}의 목차 흐름을 따라가며 읽기 좋습니다."
        reasons.append({"isbn13": book["isbn13"], "reason": text[:140]})
    return {"reasons": reasons}


async def evaluate_cases(
    cases: list[dict[str, Any]],
    books: list[Book],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """모든 평가 케이스에 대해 rank -> explain을 실행하고 결과를 반환한다."""
    _ensure_repo_root()
    from app.core.config import settings
    from app.features.recommendations.explain import explain, verify_reason
    from app.features.recommendations.rank import rank
    from app.integrations.llm import client as llm_client

    orig_embed = llm_client.embed
    orig_chat_json = llm_client.chat_json
    if dry_run:
        # 가짜는 키워드 인자를 **kwargs로 받으므로 시그니처가 달라 setattr로 바꾼다
        setattr(llm_client, "embed", _dry_run_embed)  # noqa: B010
        setattr(llm_client, "chat_json", _dry_run_chat_json)  # noqa: B010

    evaluated: list[dict[str, Any]] = []
    try:
        for case in cases:
            candidates = filter_books_for_page_range(books, case["page_range"])
            started = time.monotonic()
            picks = await rank(case["concern"], candidates, n=3)
            reasons = await explain(case["concern"], picks)
            latency_ms = int((time.monotonic() - started) * 1000)

            pick_rows = []
            for pick, reason in zip(picks, reasons, strict=True):
                grounded = (
                    verify_reason(reason.text, case["concern"], pick.book)
                    if reason.type == "llm"
                    else True
                )
                pick_rows.append(
                    {
                        "isbn13": pick.book.isbn13,
                        "title": pick.book.title,
                        "author": pick.book.author,
                        "pages": pick.book.pages,
                        "score": round(pick.score, 6) if pick.score is not None else None,
                        "reason": reason.text,
                        "reason_type": reason.type,
                        "grounded": grounded,
                        "relevance_score": None,
                    }
                )

            evaluated.append(
                {
                    "id": case["id"],
                    "age_group": case["age_group"],
                    "kdc": case["kdc"],
                    "page_range": case["page_range"],
                    "concern": case["concern"],
                    "candidate_count": len(candidates),
                    "latency_ms": latency_ms,
                    "picks": pick_rows,
                }
            )
    finally:
        llm_client.embed = orig_embed
        llm_client.chat_json = orig_chat_json

    return {
        "metadata": {
            "generated_at": datetime.now(UTC).isoformat(),
            "mode": "dry_run" if dry_run else "live",
            "embedding_model": "dry-run" if dry_run else settings.embedding_model,
            "llm_model": "dry-run" if dry_run else settings.llm_model,
            "case_count": len(evaluated),
            "book_count": len(books),
        },
        "cases": evaluated,
    }


def load_cases(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_books(path: Path) -> list[Book]:
    _ensure_repo_root()
    from app.features.recommendations.schemas import Book

    raw = json.loads(path.read_text(encoding="utf-8"))
    return [Book.model_validate(item) for item in raw]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="이슈 #5 추천 순위·이유 평가 실행기")
    parser.add_argument("--cases", type=Path, default=_DEFAULT_CASES)
    parser.add_argument("--books", type=Path, default=_DEFAULT_BOOKS)
    parser.add_argument("--output", type=Path, default=_DEFAULT_OUTPUT)
    parser.add_argument("--dry-run", action="store_true", help="외부 API 없이 가짜 모델로 실행")
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    books = load_books(args.books)
    result = asyncio.run(evaluate_cases(cases, books, dry_run=args.dry_run))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {len(result['cases'])} cases to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
