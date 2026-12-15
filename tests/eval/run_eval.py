"""이슈 #5 평가 세트 실행 스크립트.

사용법:
  uv run python tests/eval/run_eval.py --dry-run
  uv run python tests/eval/run_eval.py --output tests/eval/results/latest.json
  uv run python tests/eval/run_eval.py --spot-check eval-30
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
    from app.modules.web.recommendations.schemas import Book

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_CASES = Path(__file__).resolve().parent / "cases.json"
_DEFAULT_BOOKS = Path(__file__).resolve().parent / "fixtures" / "books.json"
_DEFAULT_OUTPUT = Path(__file__).resolve().parent / "results" / "latest.json"


def _ensure_repo_root() -> None:
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))


def filter_books_for_page_range(books: list[Book], page_range: str) -> list[Book]:
    """프로덕션 3단계 쪽수 필터(books.filter_pages)를 그대로 사용한다."""
    _ensure_repo_root()
    from app.modules.web.recommendations.books import filter_pages

    return filter_pages(books, page_range)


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
    if kwargs.get("schema_name") == "book_rerank_top5":
        concern_vec = _char_ngram_vector(str(payload.get("concern", "")))
        scored = []
        for book in payload.get("books", []):
            text = f"{book.get('title', '')} {book.get('intro', '')} {book.get('toc', '')}"
            vec = _char_ngram_vector(text)
            sim = sum(a * b for a, b in zip(concern_vec, vec, strict=True))
            scored.append((sim, int(book["idx"])))
        scored.sort(key=lambda item: (-item[0], item[1]))
        top_k = int(payload.get("top_k") or 5)
        return {"top_picks": [{"idx": idx, "fit": 3} for _, idx in scored[:top_k]]}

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
    from app.integrations.llm import client as llm_client
    from app.modules.web.recommendations.explain import explain, verify_reason
    from app.modules.web.recommendations.rank import rank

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
                    "expected_isbns": list(case.get("expected_isbns") or []),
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
    from app.modules.web.recommendations.schemas import Book

    raw = json.loads(path.read_text(encoding="utf-8"))
    return [Book.model_validate(item) for item in raw]


async def spot_check_case(case: dict[str, Any]) -> dict[str, Any]:
    """단일 케이스를 실제 파이프라인(1~5단계)으로 점검하고 요약만 반환한다(파일 저장 없음).

    예스24 약관과 개인정보 규칙을 지키기 위해 concern 원문과
    예스24 소개·목차·표지는 반환하지 않는다.
    """
    _ensure_repo_root()
    from app.modules.web.recommendations import books, candidates, explain, rank

    t0 = time.monotonic()
    cand_result = await candidates.fetch_candidates(case["age_group"], list(case["kdc"]))
    t1 = time.monotonic()
    fetched = await books.fetch_books(cand_result.candidates)
    filtered = books.filter_pages(fetched, case["page_range"])
    t2 = time.monotonic()

    ranked_all = await rank.rank(case["concern"], filtered, n=len(filtered)) if filtered else []
    top3 = ranked_all[:3]
    t3 = time.monotonic()
    reasons = await explain.explain(case["concern"], top3) if top3 else []
    t4 = time.monotonic()

    title_by_isbn = {c.isbn13: c.title for c in cand_result.candidates}
    scores = [p.score for p in ranked_all if p.score is not None]
    return {
        "id": case["id"],
        "age_group": case["age_group"],
        "kdc": case["kdc"],
        "page_range": case["page_range"],
        "funnel": {
            "raw_candidates": len(cand_result.candidates),
            "failed_kdc": cand_result.failed_kdc,
            "yes24_fetched": len(fetched),
            "page_filtered": len(filtered),
        },
        "latency_ms": {
            "stage1_candidates": int((t1 - t0) * 1000),
            "stage2_3_books_filter": int((t2 - t1) * 1000),
            "stage4_rank": int((t3 - t2) * 1000),
            "stage5_explain": int((t4 - t3) * 1000),
            "total": int((t4 - t0) * 1000),
        },
        "score_stats": {
            "max": round(max(scores), 4) if scores else None,
            "median": round(sorted(scores)[len(scores) // 2], 4) if scores else None,
            "min": round(min(scores), 4) if scores else None,
        },
        "top3": [
            {
                "rank": idx,
                "isbn13": pick.book.isbn13,
                "d4l_title": title_by_isbn.get(pick.book.isbn13, ""),
                "pages": pick.book.pages,
                "score": round(pick.score, 4) if pick.score is not None else None,
                "reason_type": reason.type,
            }
            for idx, (pick, reason) in enumerate(zip(top3, reasons, strict=True), start=1)
        ],
        "ranked_pool": [
            {
                "rank": idx,
                "isbn13": pick.book.isbn13,
                "d4l_title": title_by_isbn.get(pick.book.isbn13, ""),
                "score": round(pick.score, 4) if pick.score is not None else None,
            }
            for idx, pick in enumerate(ranked_all, start=1)
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="이슈 #5 추천 순위·이유 평가 실행기")
    parser.add_argument("--cases", type=Path, default=_DEFAULT_CASES)
    parser.add_argument("--books", type=Path, default=_DEFAULT_BOOKS)
    parser.add_argument("--output", type=Path, default=_DEFAULT_OUTPUT)
    parser.add_argument("--dry-run", action="store_true", help="외부 API 없이 가짜 모델로 실행")
    parser.add_argument(
        "--spot-check",
        metavar="CASE_ID",
        default=None,
        help="단일 케이스 실제 파이프라인 콘솔 점검(파일 저장 안 함)",
    )
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    if args.spot_check:
        target = next((c for c in cases if c["id"] == args.spot_check), None)
        if target is None:
            print(f"Case not found: {args.spot_check}", file=sys.stderr)
            return 2
        summary = asyncio.run(spot_check_case(target))
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    books = load_books(args.books)
    result = asyncio.run(evaluate_cases(cases, books, dry_run=args.dry_run))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {len(result['cases'])} cases to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
