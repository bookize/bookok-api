"""재귀적 추천 품질 개선을 위한 인메모리 라이브 평가 + LLM Judge 스크립트.

특징:
  - 실제 정보나루(1단계) → 예스24(2단계) → 쪽수 필터(3단계) 풀을 RAM에만 1회 로드한다.
  - 독립 상위 모델(기본 gpt-4o)이 필터 통과 풀 전체에 고민 적합도(0/1/2)를 자동 채점한다.
  - 동일한 실데이터 풀·정답 기준으로 여러 전략을 반복 비교할 수 있다.
  - 예스24 원문(소개·목차·표지)과 임베딩 벡터, concern 원문은 파일이나 로그에 남기지 않는다.

사용법:
  uv run python scripts/eval_live.py
  uv run python scripts/eval_live.py --ids live-01,live-06 --show-judge
  uv run python scripts/eval_live.py --judge-model gpt-4o --strategies baseline
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import numpy as np  # noqa: E402

from app.core.errors import UpstreamUnavailable  # noqa: E402
from app.integrations.llm import client as llm_client  # noqa: E402
from app.integrations.yes24 import client as yes24  # noqa: E402
from app.modules.web.recommendations import books, candidates, explain, rank  # noqa: E402
from app.modules.web.recommendations._text import (  # noqa: E402
    INTRO_MAX_CHARS,
    TOC_MAX_CHARS,
    clean_text,
    format_book_for_embedding,
    normalize_whitespace,
    truncate,
)
from app.modules.web.recommendations.schemas import CONCERN_MAX_CHARS, Book, Pick, Reason  # noqa: E402

_DEFAULT_SCENARIOS = Path(__file__).resolve().parent / "live_scenarios.json"
_DEFAULT_JUDGE_MODEL = "gpt-4o"

# OpenAI 단가 참고치 ($ / 1M tokens) — 요청당 대략적 가드레일 비교용
_PRICE_EMBED_PER_1M = 0.02  # text-embedding-3-small
_PRICE_LLM_IN_PER_1M = 0.15  # gpt-4o-mini input
_PRICE_LLM_OUT_PER_1M = 0.60  # gpt-4o-mini output

_JUDGE_SYSTEM_PROMPT = (
    "당신은 한국어 도서 추천 서비스의 엄격한 품질 평가자(Judge)입니다.\n"
    "사용자의 고민과 후보 도서 목록(제목·소개·목차)을 보고, 각 도서가 그 고민에 얼마나 "
    "적합한지 0, 1, 2점으로 채점하세요.\n"
    "채점 기준:\n"
    "- 2 (직접 적합): 책의 핵심 주제가 고민의 원인·상황·해결 방향과 직접 맞닿아 있음.\n"
    "  예: '집중력 부족·책 못 읽음' 고민 → 도파민·주의력·몰입·독서법 전문서.\n"
    "- 1 (부분 적합): 직접 주제는 아니나 인접한 관점·실천으로 유의미한 도움을 줄 수 있음.\n"
    "- 0 (부적합): 고민과 주제적 접점이 약하거나, 억지로 끌어다 붙여야만 연결되는 일반 교양·\n"
    "  인생 에세이·무관한 도서. 같은 분야(예: 철학/심리/문학)라는 이유만으로 1~2점을 주지 마세요.\n"
    "반드시 입력에 주어진 모든 isbn13에 대해 빠짐없이 JSON 형식으로만 응답하세요."
)

_JUDGE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "grades": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "isbn13": {"type": "string"},
                    "grade": {"type": "integer", "enum": [0, 1, 2]},
                },
                "required": ["isbn13", "grade"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["grades"],
    "additionalProperties": False,
}

_HYDE_SYSTEM_PROMPT = (
    "당신은 한국어 도서 검색 쿼리 확장기입니다.\n"
    "사용자의 고민을 보고, 그 고민을 직접 해결해 줄 한국어 도서의 책 소개문 핵심 문장과 "
    "주제 키워드를 2~3문장(180자 이내)으로 작성하세요.\n"
    "특정 책 제목이나 저자명은 쓰지 말고, 책 소개·목차에 등장할 법한 주제어·개념어 중심으로 "
    "작성해 JSON으로만 응답하세요."
)

_HYDE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"expanded_query": {"type": "string"}},
    "required": ["expanded_query"],
    "additionalProperties": False,
}

_RERANK_SYSTEM_PROMPT = (
    "당신은 한국어 도서 추천의 정밀 재순위 평가기입니다.\n"
    "사용자의 고민과 후보 도서 목록(idx·제목·소개·목차)을 읽고, 각 도서가 고민 해결에 얼마나 "
    "직접적으로 도움이 되는지 0~10 정수로 채점하세요.\n"
    "채점 기준:\n"
    "- 8~10: 책의 핵심 주제가 고민의 원인·상황·해결 방향과 직접 일치함\n"
    "- 6~7: 직접 주제는 아니나 인접한 관점·실천으로 유의미한 도움이 됨\n"
    "- 3~5: 느슨한 연관만 있거나 일반 교양·포괄적 인생 에세이\n"
    "- 0~2: 고민과 무관하거나 억지로 연결해야만 설명 가능함\n"
    "같은 분야라는 이유만으로 높은 점수를 주지 마세요. "
    "입력의 모든 idx에 대해 빠짐없이 JSON으로 반환하세요."
)

_RERANK_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "idx": {"type": "integer"},
                    "score": {"type": "integer", "minimum": 0, "maximum": 10},
                },
                "required": ["idx", "score"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["scores"],
    "additionalProperties": False,
}

_RERANK_1CALL_SYSTEM_PROMPT = (
    "당신은 한국어 도서 추천의 재순위 및 추천 이유 작성기입니다.\n"
    "사용자의 고민과 후보 도서 목록(idx·제목·저자·소개·목차·쪽수)을 보고:\n"
    "1. 모든 후보 도서(idx)에 고민 적합도 점수(0~10 정수)를 매기세요.\n"
    "   - 8~10: 핵심 주제가 고민과 직접 일치 / 6~7: 인접 관점으로 유의미한 도움 / "
    "0~5: 느슨·무관·억지 연결\n"
    "2. 점수가 가장 높은 상위 3권을 고르고, "
    "그중 점수가 6 이상인 책에 한해 추천 이유를 작성하세요.\n"
    "   - 제공된 책 정보(제목·저자·소개·목차·쪽수)에만 근거해 "
    "정중한 합니다체 2~3문장(300자 이내).\n"
    "   - 제공되지 않은 인물·기관·대학·작품명·수상·판매량·숫자·연령대·통계를 "
    "절대 지어내지 마세요.\n"
    '   - 부정·거절 표현을 쓰지 마세요. 점수가 6 미만인 책은 reason을 빈 문자열("")로 두세요.\n'
    "반드시 JSON 형식으로만 응답하세요."
)

_RERANK_1CALL_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "idx": {"type": "integer"},
                    "score": {"type": "integer", "minimum": 0, "maximum": 10},
                },
                "required": ["idx", "score"],
                "additionalProperties": False,
            },
        },
        "top_reasons": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "idx": {"type": "integer"},
                    "reason": {"type": "string"},
                },
                "required": ["idx", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["scores", "top_reasons"],
    "additionalProperties": False,
}

_RERANK_MIN_SCORE = 0.6  # 0~10 정규화 기준 6점 이상만 LLM 추천 이유 허용

_RERANK_V2_SYSTEM_PROMPT = (
    "당신은 한국어 도서 추천의 정밀 재순위 평가기입니다.\n"
    "사용자의 고민과 후보 도서 목록(idx·제목·소개·목차)을 읽고, 고민 해결에 가장 적합한 "
    "상위 5권(후보가 5권 미만이면 전부)만 가장 적합한 순서대로 골라 JSON으로 반환하세요.\n"
    "각 책의 적합도(fit)는 아래 엄격한 기준을 적용합니다:\n"
    "- 3 (직접 적합): 책의 핵심 주제가 고민의 원인·상황·해결 방향과 직접 일치함\n"
    "  (예: 집중력 부족·쇼츠 중독 → 도파민·주의력·몰입·중독 전문서)\n"
    "- 2 (부분 적합): 직접 주제는 아니나 인접한 관점·실천으로 명확한 도움을 줄 수 있음\n"
    "- 1 (느슨함/억지): 포괄적 인생 에세이·일반 철학·요리/육아 등 억지로 연결해야만 설명 가능\n"
    "- 0 (무관): 고민과 주제적 접점이 없음\n"
    "주의: 같은 분야(철학·심리·문학 등)라는 이유만으로 2~3점을 주지 마세요. "
    "고민에 맞는 책이 1~2권뿐이라면 나머지는 반드시 fit=1 또는 fit=0으로 매기세요. "
    "반드시 입력에 있는 idx만 중복 없이 사용하세요."
)

_RERANK_V2_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "top_picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "idx": {"type": "integer"},
                    "fit": {"type": "integer", "enum": [0, 1, 2, 3]},
                },
                "required": ["idx", "fit"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["top_picks"],
    "additionalProperties": False,
}

_RERANK_V2_1CALL_SYSTEM_PROMPT = (
    "당신은 한국어 도서 추천의 정밀 선별 및 추천 이유 작성기입니다.\n"
    "사용자의 고민과 후보 도서 목록(idx·제목·저자·소개·목차·쪽수)을 읽고, 가장 적합한 "
    "상위 3권(후보가 3권 미만이면 전부)을 가장 적합한 순서대로 골라 JSON으로 반환하세요.\n"
    "1. 각 책의 적합도(fit)를 엄격하게 판정하세요:\n"
    "   - 3 (직접 적합): 책의 핵심 주제가 고민의 원인·상황·해결 방향과 직접 일치함\n"
    "   - 2 (부분 적합): 인접한 관점·실천으로 명확한 도움을 줄 수 있음\n"
    "   - 1 (느슨함/억지): 포괄적 인생 에세이·일반 교양 등 억지로 연결해야만 설명 가능\n"
    "   - 0 (무관): 고민과 주제적 접점이 없음\n"
    "   같은 분야라는 이유만으로 2~3점을 주지 마세요.\n"
    "2. 추천 이유(reason) 작성 규칙:\n"
    '   - fit이 0 또는 1이면 reason은 반드시 빈 문자열("")로 두세요.\n'
    "   - fit이 2 또는 3인 책만 제공된 책 정보(제목·저자·소개·목차·쪽수)에만 근거해 "
    "정중한 합니다체 2~3문장(공백 포함 300자 이내)으로 작성하세요.\n"
    "   - 제공되지 않은 인물·기관·대학·작품명·수상·판매량·숫자·연령대·통계를 "
    "절대 지어내지 말고, 부정·거절 표현을 쓰지 마세요.\n"
    "반드시 입력에 있는 idx만 중복 없이 사용하세요."
)

_RERANK_V2_1CALL_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "top_picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "idx": {"type": "integer"},
                    "fit": {"type": "integer", "enum": [0, 1, 2, 3]},
                    "reason": {"type": "string"},
                },
                "required": ["idx", "fit", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["top_picks"],
    "additionalProperties": False,
}

_FIT_TO_SCORE: dict[int, float] = {0: 0.0, 1: 0.3, 2: 0.7, 3: 1.0}
_RERANK_V2_MIN_SCORE = 0.65  # fit >= 2만 LLM 추천 이유 허용

_RERANK_V3_SYSTEM_PROMPT = (
    "당신은 한국어 도서 추천의 정밀 재순위 평가기입니다.\n"
    "사용자의 고민과 후보 도서 목록(idx·제목·소개·목차)을 읽고, 고민 해결에 가장 적합한 "
    "상위 5권(후보가 5권 미만이면 전부)만 가장 적합한 순서대로 골라 JSON으로 반환하세요.\n"
    "각 책마다 먼저 고민과의 구체적 접점을 25자 이내(why)로 적은 뒤, 아래 엄격한 기준으로 "
    "적합도(fit)를 판정하세요:\n"
    "- 3 (직접 적합): 책의 핵심 주제가 고민의 구체적 원인·상황·해결 방향과 직접 일치함\n"
    "- 2 (명확한 인접 적합): 직접 주제는 아니나 고민 해결에 바로 적용할 수 있는 인접 주제·실천법\n"
    "- 1 (상위 범주만 겹침/억지): 같은 대분류·포괄적 인생 조언·일반 자기계발이거나 "
    "상위 범주만 겹치고 구체적 대상·증상이 다른 책\n"
    "  (예: 수면·피로 고민에 특정 신체 부위 운동서, AI·직무 변화 고민에 일반 독서/인생 성공기, "
    "집중력·중독 고민에 포괄적 태도/자기계발서, 부모-자녀 대화 고민에 일반 위로 에세이, "
    "무기력 고민에 단순 힐링 소설)\n"
    "- 0 (무관): 고민과 주제적 접점이 없음\n"
    "주의: 억지로 연결해야만 설명할 수 있으면 반드시 fit=1 또는 fit=0으로 매기세요. "
    "입력에 있는 idx만 중복 없이 사용하세요."
)

_RERANK_V3_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "top_picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "idx": {"type": "integer"},
                    "why": {"type": "string"},
                    "fit": {"type": "integer", "enum": [0, 1, 2, 3]},
                },
                "required": ["idx", "why", "fit"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["top_picks"],
    "additionalProperties": False,
}

_EXPLAIN_GATE_SYSTEM_PROMPT = (
    "당신은 도서 추천 서비스의 추천 이유 작성기입니다.\n"
    "반드시 아래 규칙을 지켜 JSON 형식으로만 응답하세요.\n"
    "1. 각 책의 전체 소개·목차를 검토해 사용자 고민과 직접 또는 명확히 인접한 연결이 있는지 "
    "먼저 판정(relevant: true/false)하세요.\n"
    "2. 같은 분야·포괄적 인생 조언·상위 범주만 겹치는 책(억지로 끌어다 붙여야만 설명 가능한 책)은 "
    '억지로 이유를 만들지 말고 반드시 relevant=false, reason=""로 반환하세요.\n'
    "3. relevant=true인 책만 제공된 책 정보(제목, 저자, 출판사, 소개, 목차, 쪽수)에 근거해 "
    "정중한 합니다체 2~3문장(공백 포함 300자 이내)으로 작성하세요.\n"
    "4. 제공되지 않은 인물, 기관, 대학, 지명, 다른 작품명, 수상 이력, 판매량, 숫자, "
    "연령대(예: 20대, 30대), 통계를 절대 지어내지 말고, 부정·거절 표현을 쓰지 마세요.\n"
    "5. 책마다 제공된 isbn13을 정확히 그대로 반환하세요."
)

_EXPLAIN_GATE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reasons": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "isbn13": {"type": "string"},
                    "relevant": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["isbn13", "relevant", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["reasons"],
    "additionalProperties": False,
}


@dataclass
class ScenarioPool:
    """세션 메모리에만 보관되는 단일 시나리오의 실데이터 풀과 Judge 정답."""

    scenario_id: str
    bucket: str
    age_group: str
    kdc: list[str]
    page_range: str
    concern: str
    raw_candidate_count: int
    yes24_fetched_count: int
    d4l_retries: int
    filtered_books: list[Book]
    d4l_title_by_isbn: dict[str, str]
    grades: dict[str, int] = field(default_factory=dict)  # isbn13 -> 0 | 1 | 2


@dataclass
class StrategyRun:
    """단일 시나리오에 대한 전략 실행 결과(메모리)."""

    scenario_id: str
    bucket: str
    pool_size: int
    pool_grade_counts: dict[int, int]
    picks: list[Pick]
    reasons: list[Reason]
    ranked_isbns: list[str]
    rank_ms: int
    explain_ms: int
    est_cost_usd: float


StrategyFn = Callable[[ScenarioPool], Awaitable[StrategyRun]]


def _estimate_tokens(text: str) -> int:
    """한국어·영문 혼합 텍스트의 대략적 토큰 수(약 1.5자 ≈ 1토큰 보수 추정)."""
    return max(1, int(len(text) / 1.5))


def _ndcg_at_k(relevances: list[int], ideal_relevances: list[int], k: int = 3) -> float | None:
    """Gain = 2^rel - 1 기준 NDCG@k. 풀에 rel > 0 도서가 없으면 None."""
    ideal_top = sorted(ideal_relevances, reverse=True)[:k]
    idcg = sum((2**rel - 1) / math.log2(idx + 2) for idx, rel in enumerate(ideal_top))
    if idcg <= 0.0:
        return None
    dcg = sum((2**rel - 1) / math.log2(idx + 2) for idx, rel in enumerate(relevances[:k]))
    return dcg / idcg


def _percentile(values: list[int], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = round((len(ordered) - 1) * ratio)
    return float(ordered[idx])


async def _fetch_candidates_with_retry(
    age_group: str, kdc: list[str], *, max_attempts: int = 3
) -> tuple[candidates.CandidateResult, int]:
    retries = 0
    for attempt in range(max_attempts):
        try:
            return await candidates.fetch_candidates(age_group, kdc), retries
        except UpstreamUnavailable:
            if attempt + 1 >= max_attempts:
                raise
            retries += 1
            await asyncio.sleep(1.0)
    raise AssertionError("unreachable")


async def _fetch_books_cached(
    cands: list[candidates.Candidate],
    isbn_cache: dict[str, Book | None],
) -> list[Book]:
    """세션 메모리 캐시를 활용해 중복 ISBN 예스24 호출을 줄인다(디스크 저장 없음)."""
    missing = [c for c in cands if c.isbn13 not in isbn_cache]
    if missing:
        async with yes24.new_client() as http:
            tasks = [asyncio.ensure_future(books._fetch_one(http, c)) for c in missing]
            fetched = await asyncio.gather(*tasks)
        for cand, book in zip(missing, fetched, strict=True):
            isbn_cache[cand.isbn13] = book

    out: list[Book] = []
    seen: set[str] = set()
    for cand in cands:
        if cand.isbn13 in seen:
            continue
        seen.add(cand.isbn13)
        cached = isbn_cache.get(cand.isbn13)
        if cached is not None:
            out.append(cached.model_copy(update={"loan_count": cand.loan_count}))
    return out


async def load_live_pools(
    scenarios: list[dict[str, Any]],
) -> tuple[list[ScenarioPool], dict[str, Any]]:
    """시나리오별 실데이터 풀을 RAM에 1회 로드한다."""
    isbn_cache: dict[str, Book | None] = {}
    pools: list[ScenarioPool] = []
    skipped: list[str] = []
    t_start = time.monotonic()

    for sc in scenarios:
        sc_id = sc["id"]
        try:
            cand_res, retries = await _fetch_candidates_with_retry(sc["age_group"], list(sc["kdc"]))
            fetched = await _fetch_books_cached(cand_res.candidates, isbn_cache)
        except UpstreamUnavailable as exc:
            print(f"[warn] {sc_id} skipped: {exc.source} ({exc})", file=sys.stderr)
            skipped.append(sc_id)
            continue

        filtered = books.filter_pages(fetched, sc["page_range"])
        d4l_titles = {c.isbn13: c.title for c in cand_res.candidates}
        pools.append(
            ScenarioPool(
                scenario_id=sc_id,
                bucket=sc["bucket"],
                age_group=sc["age_group"],
                kdc=list(sc["kdc"]),
                page_range=sc["page_range"],
                concern=sc["concern"],
                raw_candidate_count=len(cand_res.candidates),
                yes24_fetched_count=len(fetched),
                d4l_retries=retries,
                filtered_books=filtered,
                d4l_title_by_isbn=d4l_titles,
            )
        )

    meta = {
        "loaded_scenarios": len(pools),
        "skipped_scenarios": skipped,
        "unique_yes24_calls": len(isbn_cache),
        "load_seconds": round(time.monotonic() - t_start, 2),
    }
    return pools, meta


async def judge_pool(pool: ScenarioPool, *, judge_model: str) -> None:
    """필터 통과 풀 전체에 대해 독립 LLM Judge로 0/1/2점 적합도를 채점한다."""
    if not pool.filtered_books:
        pool.grades = {}
        return

    payload = {
        "concern": pool.concern,
        "books": [
            {
                "isbn13": b.isbn13,
                "title": clean_text(b.title),
                "author": clean_text(b.author),
                "intro": truncate(clean_text(b.intro), INTRO_MAX_CHARS),
                "toc": truncate(clean_text(b.toc), TOC_MAX_CHARS),
            }
            for b in pool.filtered_books
        ],
    }
    data = await llm_client.chat_json(
        _JUDGE_SYSTEM_PROMPT,
        json.dumps(payload, ensure_ascii=False),
        json_schema=_JUDGE_JSON_SCHEMA,
        schema_name="book_relevance_grades",
        model=judge_model,
        temperature=0.0,
        max_tokens=1200,
    )
    grades: dict[str, int] = {}
    for item in data.get("grades", []):
        if isinstance(item, dict):
            isbn = item.get("isbn13")
            grade = item.get("grade")
            if isinstance(isbn, str) and isinstance(grade, int) and grade in (0, 1, 2):
                grades[isbn] = grade
    pool.grades = {b.isbn13: grades.get(b.isbn13, 0) for b in pool.filtered_books}


def _pool_grade_counts(pool: ScenarioPool) -> dict[int, int]:
    return {
        0: sum(1 for g in pool.grades.values() if g == 0),
        1: sum(1 for g in pool.grades.values() if g == 1),
        2: sum(1 for g in pool.grades.values() if g == 2),
    }


def _empty_run(pool: ScenarioPool) -> StrategyRun:
    return StrategyRun(
        scenario_id=pool.scenario_id,
        bucket=pool.bucket,
        pool_size=0,
        pool_grade_counts=_pool_grade_counts(pool),
        picks=[],
        reasons=[],
        ranked_isbns=[],
        rank_ms=0,
        explain_ms=0,
        est_cost_usd=0.0,
    )


def _compact_books_payload(
    concern: str, filtered: list[Book], *, intro_chars: int = 220, toc_chars: int = 100
) -> str:
    payload = {
        "concern": concern,
        "books": [
            {
                "idx": idx,
                "title": clean_text(b.title),
                "author": clean_text(b.author),
                "intro": truncate(clean_text(b.intro), intro_chars),
                "toc": truncate(clean_text(b.toc), toc_chars),
                "pages": b.pages,
            }
            for idx, b in enumerate(filtered)
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


async def _explain_with_min_score(
    concern: str, top3: list[Pick], *, min_score: float
) -> list[Reason]:
    """기존 explain.explain을 그대로 쓰되 실험용 관련도 하한(min_score)만 적용한다."""
    gated = [
        Pick(
            book=p.book,
            score=max(p.score, explain.MIN_RELEVANCE_SCORE)
            if (p.score is not None and p.score >= min_score)
            else 0.0,
        )
        for p in top3
    ]
    return await explain.explain(concern, gated)


async def _rank_by_embedding(concern: str, pool_books: list[Book]) -> list[Pick]:
    """과거 프로덕션(text-embedding-3-small 코사인 유사도) 대조군 재현용."""
    concern_text = truncate(normalize_whitespace(concern), CONCERN_MAX_CHARS)
    texts = [concern_text, *(format_book_for_embedding(b) for b in pool_books)]
    vectors = await llm_client.embed(texts)
    q = np.asarray(vectors[0], dtype=np.float64)
    q_unit = q / float(np.linalg.norm(q))
    scored: list[tuple[float, int, Book]] = []
    for idx, book in enumerate(pool_books):
        v = np.asarray(vectors[idx + 1], dtype=np.float64)
        norm = float(np.linalg.norm(v))
        sim = float(np.clip(np.dot(q_unit, v / norm), -1.0, 1.0)) if norm > 0 else -1.0
        scored.append((sim, idx, book))
    scored.sort(key=lambda item: (-item[0], -item[2].loan_count, item[1]))
    return [Pick(book=b, score=s) for s, _, b in scored]


async def run_baseline_strategy(pool: ScenarioPool) -> StrategyRun:
    """과거 임베딩 베이스라인(text-embedding-3-small + MIN_RELEVANCE=0.22) 실행."""
    if not pool.filtered_books:
        return _empty_run(pool)

    t0 = time.monotonic()
    ranked_all = await _rank_by_embedding(pool.concern, pool.filtered_books)
    t1 = time.monotonic()
    top3 = ranked_all[:3]
    reasons = await _explain_with_min_score(pool.concern, top3, min_score=0.22)
    t2 = time.monotonic()

    # 대략적 AI 비용 추정 (임베딩 1회 + LLM 1회)
    embed_chars = len(pool.concern) + sum(
        min(1000, len(b.title) + len(b.intro or "") + len(b.toc or "")) for b in pool.filtered_books
    )
    embed_tokens = _estimate_tokens("x" * embed_chars)
    llm_targets = [p for p in top3 if p.score is not None and p.score >= 0.22]
    llm_in_tokens = (
        _estimate_tokens(explain._build_user_prompt(pool.concern, llm_targets)) + 250
        if llm_targets
        else 0
    )
    llm_out_tokens = sum(_estimate_tokens(r.text) for r in reasons if r.type == "llm") + (
        40 if llm_targets else 0
    )
    est_cost = (
        (embed_tokens / 1_000_000) * _PRICE_EMBED_PER_1M
        + (llm_in_tokens / 1_000_000) * _PRICE_LLM_IN_PER_1M
        + (llm_out_tokens / 1_000_000) * _PRICE_LLM_OUT_PER_1M
    )

    return StrategyRun(
        scenario_id=pool.scenario_id,
        bucket=pool.bucket,
        pool_size=len(pool.filtered_books),
        pool_grade_counts=_pool_grade_counts(pool),
        picks=top3,
        reasons=reasons,
        ranked_isbns=[p.book.isbn13 for p in ranked_all],
        rank_ms=int((t1 - t0) * 1000),
        explain_ms=int((t2 - t1) * 1000),
        est_cost_usd=est_cost,
    )


async def run_prod_strategy(pool: ScenarioPool) -> StrategyRun:
    """현재 프로덕션 파이프라인(rank.rank(n=3) -> explain.explain) 직접 실행."""
    if not pool.filtered_books:
        return _empty_run(pool)

    t0 = time.monotonic()
    top3 = await rank.rank(pool.concern, pool.filtered_books, n=3)
    t1 = time.monotonic()
    reasons = await explain.explain(pool.concern, top3)
    t2 = time.monotonic()

    top_isbns = [p.book.isbn13 for p in top3]
    top_set = set(top_isbns)
    rest_isbns = [
        b.isbn13
        for b in sorted(
            (b for b in pool.filtered_books if b.isbn13 not in top_set),
            key=lambda b: -b.loan_count,
        )
    ]

    rank_in_tokens = _estimate_tokens(
        rank._SYSTEM_PROMPT
        + rank._build_user_prompt(
            truncate(normalize_whitespace(pool.concern), CONCERN_MAX_CHARS),
            pool.filtered_books,
            min(len(pool.filtered_books), rank.RERANK_TOP_K),
        )
    )
    rank_out_tokens = min(len(pool.filtered_books), rank.RERANK_TOP_K) * 10 + 20
    llm_targets = [p for p in top3 if explain._wants_llm(p)]
    llm_in_tokens = (
        _estimate_tokens(explain._build_user_prompt(pool.concern, llm_targets)) + 250
        if llm_targets
        else 0
    )
    llm_out_tokens = sum(_estimate_tokens(r.text) for r in reasons if r.type == "llm") + (
        40 if llm_targets else 0
    )
    est_cost = ((rank_in_tokens + llm_in_tokens) / 1_000_000) * _PRICE_LLM_IN_PER_1M + (
        (rank_out_tokens + llm_out_tokens) / 1_000_000
    ) * _PRICE_LLM_OUT_PER_1M

    return StrategyRun(
        scenario_id=pool.scenario_id,
        bucket=pool.bucket,
        pool_size=len(pool.filtered_books),
        pool_grade_counts=_pool_grade_counts(pool),
        picks=top3,
        reasons=reasons,
        ranked_isbns=top_isbns + rest_isbns,
        rank_ms=int((t1 - t0) * 1000),
        explain_ms=int((t2 - t1) * 1000),
        est_cost_usd=est_cost,
    )


async def run_hyde_embed_strategy(pool: ScenarioPool) -> StrategyRun:
    """실험 전략 1: gpt-4o-mini로 고민을 도서 소개 문체로 확장한 뒤 임베딩 순위."""
    if not pool.filtered_books:
        return _empty_run(pool)

    t0 = time.monotonic()
    hyde_user = json.dumps({"concern": pool.concern}, ensure_ascii=False)
    hyde_data = await llm_client.chat_json(
        _HYDE_SYSTEM_PROMPT,
        hyde_user,
        json_schema=_HYDE_JSON_SCHEMA,
        schema_name="hyde_query",
        temperature=0.0,
        max_tokens=200,
    )
    expanded = str(hyde_data.get("expanded_query") or "").strip()
    query_for_embed = f"{pool.concern} {expanded}".strip() if expanded else pool.concern
    ranked_all = await _rank_by_embedding(query_for_embed, pool.filtered_books)
    t1 = time.monotonic()
    top3 = ranked_all[:3]
    reasons = await _explain_with_min_score(pool.concern, top3, min_score=0.22)
    t2 = time.monotonic()

    hyde_in_tokens = _estimate_tokens(_HYDE_SYSTEM_PROMPT + hyde_user)
    hyde_out_tokens = _estimate_tokens(expanded) + 20
    embed_chars = len(query_for_embed) + sum(
        min(1000, len(b.title) + len(b.intro or "") + len(b.toc or "")) for b in pool.filtered_books
    )
    embed_tokens = _estimate_tokens("x" * embed_chars)
    llm_targets = [p for p in top3 if explain._wants_llm(p)]
    llm_in_tokens = _estimate_tokens(explain._build_user_prompt(pool.concern, llm_targets)) + 250
    llm_out_tokens = sum(_estimate_tokens(r.text) for r in reasons if r.type == "llm") + 40
    est_cost = (
        (embed_tokens / 1_000_000) * _PRICE_EMBED_PER_1M
        + ((hyde_in_tokens + llm_in_tokens) / 1_000_000) * _PRICE_LLM_IN_PER_1M
        + ((hyde_out_tokens + llm_out_tokens) / 1_000_000) * _PRICE_LLM_OUT_PER_1M
    )

    return StrategyRun(
        scenario_id=pool.scenario_id,
        bucket=pool.bucket,
        pool_size=len(pool.filtered_books),
        pool_grade_counts=_pool_grade_counts(pool),
        picks=top3,
        reasons=reasons,
        ranked_isbns=[p.book.isbn13 for p in ranked_all],
        rank_ms=int((t1 - t0) * 1000),
        explain_ms=int((t2 - t1) * 1000),
        est_cost_usd=est_cost,
    )


async def run_llm_rerank_strategy(pool: ScenarioPool) -> StrategyRun:
    """실험 전략 2: gpt-4o-mini 1회 리랭킹(0~10) + 6점 이상만 기존 explain 호출."""
    if not pool.filtered_books:
        return _empty_run(pool)

    t0 = time.monotonic()
    user_prompt = _compact_books_payload(pool.concern, pool.filtered_books)
    data = await llm_client.chat_json(
        _RERANK_SYSTEM_PROMPT,
        user_prompt,
        json_schema=_RERANK_JSON_SCHEMA,
        schema_name="book_rerank_scores",
        temperature=0.0,
        max_tokens=800,
    )
    score_by_idx: dict[int, float] = {}
    for item in data.get("scores", []):
        if isinstance(item, dict):
            idx = item.get("idx")
            raw = item.get("score")
            if isinstance(idx, int) and isinstance(raw, int):
                score_by_idx[idx] = max(0, min(10, raw)) / 10.0

    scored = [(score_by_idx.get(idx, 0.0), idx, b) for idx, b in enumerate(pool.filtered_books)]
    scored.sort(key=lambda item: (-item[0], -item[2].loan_count, item[1]))
    ranked_all = [Pick(book=b, score=s) for s, _, b in scored]
    t1 = time.monotonic()

    top3 = ranked_all[:3]
    reasons = await _explain_with_min_score(pool.concern, top3, min_score=_RERANK_MIN_SCORE)
    t2 = time.monotonic()

    rerank_in_tokens = _estimate_tokens(_RERANK_SYSTEM_PROMPT + user_prompt)
    rerank_out_tokens = len(pool.filtered_books) * 10 + 25
    llm_targets = [p for p in top3 if p.score is not None and p.score >= _RERANK_MIN_SCORE]
    llm_in_tokens = (
        _estimate_tokens(explain._build_user_prompt(pool.concern, llm_targets)) + 250
        if llm_targets
        else 0
    )
    llm_out_tokens = sum(_estimate_tokens(r.text) for r in reasons if r.type == "llm") + (
        40 if llm_targets else 0
    )
    est_cost = ((rerank_in_tokens + llm_in_tokens) / 1_000_000) * _PRICE_LLM_IN_PER_1M + (
        (rerank_out_tokens + llm_out_tokens) / 1_000_000
    ) * _PRICE_LLM_OUT_PER_1M

    return StrategyRun(
        scenario_id=pool.scenario_id,
        bucket=pool.bucket,
        pool_size=len(pool.filtered_books),
        pool_grade_counts=_pool_grade_counts(pool),
        picks=top3,
        reasons=reasons,
        ranked_isbns=[p.book.isbn13 for p in ranked_all],
        rank_ms=int((t1 - t0) * 1000),
        explain_ms=int((t2 - t1) * 1000),
        est_cost_usd=est_cost,
    )


async def run_llm_rerank_1call_strategy(pool: ScenarioPool) -> StrategyRun:
    """실험 전략 3: gpt-4o-mini 1회 호출로 리랭킹(0~10)+이유 생성 동시 수행 후 verify_reason."""
    if not pool.filtered_books:
        return _empty_run(pool)

    t0 = time.monotonic()
    user_prompt = _compact_books_payload(
        pool.concern, pool.filtered_books, intro_chars=300, toc_chars=120
    )
    data = await llm_client.chat_json(
        _RERANK_1CALL_SYSTEM_PROMPT,
        user_prompt,
        json_schema=_RERANK_1CALL_JSON_SCHEMA,
        schema_name="book_rerank_and_reasons",
        temperature=0.0,
        max_tokens=1600,
    )
    score_by_idx: dict[int, float] = {}
    for item in data.get("scores", []):
        if isinstance(item, dict):
            idx = item.get("idx")
            raw = item.get("score")
            if isinstance(idx, int) and isinstance(raw, int):
                score_by_idx[idx] = max(0, min(10, raw)) / 10.0

    reason_by_idx: dict[int, str] = {}
    for item in data.get("top_reasons", []):
        if isinstance(item, dict):
            idx = item.get("idx")
            text = item.get("reason")
            if isinstance(idx, int) and isinstance(text, str) and idx not in reason_by_idx:
                reason_by_idx[idx] = text

    scored = [(score_by_idx.get(idx, 0.0), idx, b) for idx, b in enumerate(pool.filtered_books)]
    scored.sort(key=lambda item: (-item[0], -item[2].loan_count, item[1]))
    ranked_all = [Pick(book=b, score=s) for s, _, b in scored]
    top3_scored = scored[:3]
    top3 = [Pick(book=b, score=s) for s, _, b in top3_scored]

    reasons: list[Reason] = []
    for score_val, orig_idx, book in top3_scored:
        raw_reason = reason_by_idx.get(orig_idx, "")
        if (
            score_val >= _RERANK_MIN_SCORE
            and raw_reason
            and explain.verify_reason(raw_reason, pool.concern, book)
        ):
            reasons.append(Reason(isbn13=book.isbn13, text=clean_text(raw_reason), type="llm"))
        else:
            reasons.append(explain._template_reason(book.isbn13))
    t1 = time.monotonic()

    in_tokens = _estimate_tokens(_RERANK_1CALL_SYSTEM_PROMPT + user_prompt)
    out_tokens = (
        len(pool.filtered_books) * 10
        + sum(_estimate_tokens(r.text) for r in reasons if r.type == "llm")
        + 50
    )
    est_cost = (in_tokens / 1_000_000) * _PRICE_LLM_IN_PER_1M + (
        out_tokens / 1_000_000
    ) * _PRICE_LLM_OUT_PER_1M

    return StrategyRun(
        scenario_id=pool.scenario_id,
        bucket=pool.bucket,
        pool_size=len(pool.filtered_books),
        pool_grade_counts=_pool_grade_counts(pool),
        picks=top3,
        reasons=reasons,
        ranked_isbns=[p.book.isbn13 for p in ranked_all],
        rank_ms=int((t1 - t0) * 1000),
        explain_ms=0,
        est_cost_usd=est_cost,
    )


async def run_llm_rerank_v2_strategy(pool: ScenarioPool) -> StrategyRun:
    """Round 2 전략 A: 상위 5권만 출력 + 엄격한 0~3점 루브릭 + fit>=2만 기존 explain 호출."""
    if not pool.filtered_books:
        return _empty_run(pool)

    t0 = time.monotonic()
    user_prompt = _compact_books_payload(
        pool.concern, pool.filtered_books, intro_chars=280, toc_chars=120
    )
    data = await llm_client.chat_json(
        _RERANK_V2_SYSTEM_PROMPT,
        user_prompt,
        json_schema=_RERANK_V2_JSON_SCHEMA,
        schema_name="book_rerank_v2_top5",
        temperature=0.0,
        max_tokens=220,
    )

    n_books = len(pool.filtered_books)
    picked_order: list[tuple[int, float]] = []
    seen: set[int] = set()
    for item in data.get("top_picks", []):
        if not isinstance(item, dict):
            continue
        idx = item.get("idx")
        fit = item.get("fit")
        if (
            isinstance(idx, int)
            and isinstance(fit, int)
            and 0 <= idx < n_books
            and idx not in seen
            and fit in _FIT_TO_SCORE
        ):
            seen.add(idx)
            picked_order.append((idx, _FIT_TO_SCORE[fit]))

    # LLM이 고른 순서와 fit을 존중하되, fit 내림차순으로 정렬(동점 시 LLM 출력 순 유지)
    picked_order.sort(key=lambda pair: -pair[1])
    rest = [
        (idx, 0.0)
        for idx in sorted(
            (i for i in range(n_books) if i not in seen),
            key=lambda i: (-pool.filtered_books[i].loan_count, i),
        )
    ]
    full_order = picked_order + rest
    ranked_all = [Pick(book=pool.filtered_books[idx], score=score) for idx, score in full_order]
    t1 = time.monotonic()

    top3 = ranked_all[:3]
    reasons = await _explain_with_min_score(pool.concern, top3, min_score=_RERANK_V2_MIN_SCORE)
    t2 = time.monotonic()

    rerank_in_tokens = _estimate_tokens(_RERANK_V2_SYSTEM_PROMPT + user_prompt)
    rerank_out_tokens = len(picked_order) * 10 + 20
    llm_targets = [p for p in top3 if p.score is not None and p.score >= _RERANK_V2_MIN_SCORE]
    llm_in_tokens = (
        _estimate_tokens(explain._build_user_prompt(pool.concern, llm_targets)) + 250
        if llm_targets
        else 0
    )
    llm_out_tokens = sum(_estimate_tokens(r.text) for r in reasons if r.type == "llm") + (
        40 if llm_targets else 0
    )
    est_cost = ((rerank_in_tokens + llm_in_tokens) / 1_000_000) * _PRICE_LLM_IN_PER_1M + (
        (rerank_out_tokens + llm_out_tokens) / 1_000_000
    ) * _PRICE_LLM_OUT_PER_1M

    return StrategyRun(
        scenario_id=pool.scenario_id,
        bucket=pool.bucket,
        pool_size=n_books,
        pool_grade_counts=_pool_grade_counts(pool),
        picks=top3,
        reasons=reasons,
        ranked_isbns=[p.book.isbn13 for p in ranked_all],
        rank_ms=int((t1 - t0) * 1000),
        explain_ms=int((t2 - t1) * 1000),
        est_cost_usd=est_cost,
    )


async def run_llm_rerank_v2_1call_strategy(pool: ScenarioPool) -> StrategyRun:
    """Round 2 전략 B: 1회 호출로 상위 3권 선별 + 엄격한 0~3점 + fit>=2 이유 동시 생성."""
    if not pool.filtered_books:
        return _empty_run(pool)

    t0 = time.monotonic()
    user_prompt = _compact_books_payload(
        pool.concern, pool.filtered_books, intro_chars=300, toc_chars=120
    )
    data = await llm_client.chat_json(
        _RERANK_V2_1CALL_SYSTEM_PROMPT,
        user_prompt,
        json_schema=_RERANK_V2_1CALL_JSON_SCHEMA,
        schema_name="book_rerank_v2_top3_1call",
        temperature=0.0,
        max_tokens=1100,
    )

    n_books = len(pool.filtered_books)
    picked_items: list[tuple[int, float, str]] = []
    seen: set[int] = set()
    for item in data.get("top_picks", []):
        if not isinstance(item, dict):
            continue
        idx = item.get("idx")
        fit = item.get("fit")
        reason_text = item.get("reason")
        if (
            isinstance(idx, int)
            and isinstance(fit, int)
            and isinstance(reason_text, str)
            and 0 <= idx < n_books
            and idx not in seen
            and fit in _FIT_TO_SCORE
        ):
            seen.add(idx)
            picked_items.append((idx, _FIT_TO_SCORE[fit], reason_text))

    picked_items.sort(key=lambda triple: -triple[1])
    rest_indices = sorted(
        (i for i in range(n_books) if i not in seen),
        key=lambda i: (-pool.filtered_books[i].loan_count, i),
    )
    full_items = picked_items + [(idx, 0.0, "") for idx in rest_indices]
    top3_items = full_items[:3]
    top3 = [Pick(book=pool.filtered_books[idx], score=score) for idx, score, _ in top3_items]

    reasons: list[Reason] = []
    for idx, score_val, raw_reason in top3_items:
        book = pool.filtered_books[idx]
        if (
            score_val >= _RERANK_V2_MIN_SCORE
            and raw_reason.strip()
            and explain.verify_reason(raw_reason, pool.concern, book)
        ):
            reasons.append(Reason(isbn13=book.isbn13, text=clean_text(raw_reason), type="llm"))
        else:
            reasons.append(explain._template_reason(book.isbn13))
    t1 = time.monotonic()

    in_tokens = _estimate_tokens(_RERANK_V2_1CALL_SYSTEM_PROMPT + user_prompt)
    out_tokens = (
        len(top3_items) * 14
        + sum(_estimate_tokens(r.text) for r in reasons if r.type == "llm")
        + 30
    )
    est_cost = (in_tokens / 1_000_000) * _PRICE_LLM_IN_PER_1M + (
        out_tokens / 1_000_000
    ) * _PRICE_LLM_OUT_PER_1M

    return StrategyRun(
        scenario_id=pool.scenario_id,
        bucket=pool.bucket,
        pool_size=n_books,
        pool_grade_counts=_pool_grade_counts(pool),
        picks=top3,
        reasons=reasons,
        ranked_isbns=[pool.filtered_books[idx].isbn13 for idx, _, _ in full_items],
        rank_ms=int((t1 - t0) * 1000),
        explain_ms=0,
        est_cost_usd=est_cost,
    )


async def _explain_with_self_gate(
    concern: str, top3: list[Pick], *, min_score: float
) -> list[Reason]:
    """Stage 5 자체 relevant 게이트를 포함한 추천 이유 생성 + verify_reason."""
    llm_targets = [p for p in top3 if p.score is not None and p.score >= min_score]
    if not llm_targets:
        return [explain._template_reason(p.book.isbn13) for p in top3]

    reason_by_isbn: dict[str, str] = {}
    try:
        data = await llm_client.chat_json(
            _EXPLAIN_GATE_SYSTEM_PROMPT,
            explain._build_user_prompt(concern, llm_targets),
            json_schema=_EXPLAIN_GATE_JSON_SCHEMA,
            schema_name="book_reasons_gated",
            max_tokens=explain.REASON_MAX_TOKENS,
        )
        for item in data.get("reasons", []):
            if not isinstance(item, dict):
                continue
            isbn = item.get("isbn13")
            relevant = item.get("relevant")
            text = item.get("reason")
            if (
                isinstance(isbn, str)
                and relevant is True
                and isinstance(text, str)
                and isbn not in reason_by_isbn
            ):
                reason_by_isbn[isbn] = text
    except Exception:
        return [explain._template_reason(p.book.isbn13) for p in top3]

    results: list[Reason] = []
    for pick in top3:
        if pick.score is None or pick.score < min_score:
            results.append(explain._template_reason(pick.book.isbn13))
            continue
        raw_reason = reason_by_isbn.get(pick.book.isbn13)
        if raw_reason and explain.verify_reason(raw_reason, concern, pick.book):
            results.append(Reason(isbn13=pick.book.isbn13, text=clean_text(raw_reason), type="llm"))
        else:
            results.append(explain._template_reason(pick.book.isbn13))
    return results


async def _run_rerank_v3_core(pool: ScenarioPool, *, use_explain_gate: bool) -> StrategyRun:
    """Round 3: why-before-fit + 상위 범주 겹침 배제 루브릭(+ 선택적 Stage 5 자체 게이트)."""
    if not pool.filtered_books:
        return _empty_run(pool)

    t0 = time.monotonic()
    user_prompt = _compact_books_payload(
        pool.concern, pool.filtered_books, intro_chars=280, toc_chars=120
    )
    data = await llm_client.chat_json(
        _RERANK_V3_SYSTEM_PROMPT,
        user_prompt,
        json_schema=_RERANK_V3_JSON_SCHEMA,
        schema_name="book_rerank_v3_top5",
        temperature=0.0,
        max_tokens=360,
    )

    n_books = len(pool.filtered_books)
    picked_order: list[tuple[int, float]] = []
    seen: set[int] = set()
    for item in data.get("top_picks", []):
        if not isinstance(item, dict):
            continue
        idx = item.get("idx")
        fit = item.get("fit")
        if (
            isinstance(idx, int)
            and isinstance(fit, int)
            and 0 <= idx < n_books
            and idx not in seen
            and fit in _FIT_TO_SCORE
        ):
            seen.add(idx)
            picked_order.append((idx, _FIT_TO_SCORE[fit]))

    picked_order.sort(key=lambda pair: -pair[1])
    rest = [
        (idx, 0.0)
        for idx in sorted(
            (i for i in range(n_books) if i not in seen),
            key=lambda i: (-pool.filtered_books[i].loan_count, i),
        )
    ]
    full_order = picked_order + rest
    ranked_all = [Pick(book=pool.filtered_books[idx], score=score) for idx, score in full_order]
    t1 = time.monotonic()

    top3 = ranked_all[:3]
    if use_explain_gate:
        reasons = await _explain_with_self_gate(pool.concern, top3, min_score=_RERANK_V2_MIN_SCORE)
    else:
        reasons = await _explain_with_min_score(pool.concern, top3, min_score=_RERANK_V2_MIN_SCORE)
    t2 = time.monotonic()

    rerank_in_tokens = _estimate_tokens(_RERANK_V3_SYSTEM_PROMPT + user_prompt)
    rerank_out_tokens = len(picked_order) * 26 + 20
    llm_targets = [p for p in top3 if p.score is not None and p.score >= _RERANK_V2_MIN_SCORE]
    llm_in_tokens = (
        _estimate_tokens(explain._build_user_prompt(pool.concern, llm_targets)) + 280
        if llm_targets
        else 0
    )
    llm_out_tokens = sum(_estimate_tokens(r.text) for r in reasons if r.type == "llm") + (
        50 if llm_targets else 0
    )
    est_cost = ((rerank_in_tokens + llm_in_tokens) / 1_000_000) * _PRICE_LLM_IN_PER_1M + (
        (rerank_out_tokens + llm_out_tokens) / 1_000_000
    ) * _PRICE_LLM_OUT_PER_1M

    return StrategyRun(
        scenario_id=pool.scenario_id,
        bucket=pool.bucket,
        pool_size=n_books,
        pool_grade_counts=_pool_grade_counts(pool),
        picks=top3,
        reasons=reasons,
        ranked_isbns=[p.book.isbn13 for p in ranked_all],
        rank_ms=int((t1 - t0) * 1000),
        explain_ms=int((t2 - t1) * 1000),
        est_cost_usd=est_cost,
    )


async def run_llm_rerank_v3_strict_strategy(pool: ScenarioPool) -> StrategyRun:
    """Round 3 전략 A: why-before-fit + 상위 범주 배제 루브릭 + 기존 explain."""
    return await _run_rerank_v3_core(pool, use_explain_gate=False)


async def run_llm_rerank_v3_dual_gate_strategy(pool: ScenarioPool) -> StrategyRun:
    """Round 3 전략 B: v3_strict + Stage 5 explain 자체 relevant 게이트."""
    return await _run_rerank_v3_core(pool, use_explain_gate=True)


STRATEGIES: dict[str, StrategyFn] = {
    "baseline": run_baseline_strategy,
    "prod": run_prod_strategy,
    "hyde_embed": run_hyde_embed_strategy,
    "llm_rerank": run_llm_rerank_strategy,
    "llm_rerank_1call": run_llm_rerank_1call_strategy,
    "llm_rerank_v2": run_llm_rerank_v2_strategy,
    "llm_rerank_v2_1call": run_llm_rerank_v2_1call_strategy,
    "llm_rerank_v3_strict": run_llm_rerank_v3_strict_strategy,
    "llm_rerank_v3_dual_gate": run_llm_rerank_v3_dual_gate_strategy,
}


def summarize_strategy(pools: list[ScenarioPool], runs: list[StrategyRun]) -> dict[str, Any]:
    """재귀 개선용 핵심 지표 4축(Pool Hit, NDCG@3/Hit@1, 억지 연결률, 가드레일)을 집계한다."""
    pool_by_id = {p.scenario_id: p for p in pools}

    pool_has_2 = 0
    ndcgs: list[float] = []
    hit1_hits = 0
    hit3_hits = 0
    hit_total = 0

    zero_picks = 0
    forced_llm = 0
    rel2_picks = 0
    rel2_llm = 0
    total_picks = 0
    total_llm = 0

    rank_latencies: list[int] = []
    explain_latencies: list[int] = []
    ai_latencies: list[int] = []
    costs: list[float] = []
    per_scenario: list[dict[str, Any]] = []

    for run in runs:
        pool = pool_by_id[run.scenario_id]
        all_grades = list(pool.grades.values())
        pick_grades = [pool.grades.get(p.book.isbn13, 0) for p in run.picks]
        has_grade_2 = any(g == 2 for g in all_grades)
        if has_grade_2:
            pool_has_2 += 1
            hit_total += 1
            if pick_grades and pick_grades[0] == 2:
                hit1_hits += 1
            if 2 in pick_grades[:3]:
                hit3_hits += 1

        ndcg = _ndcg_at_k(pick_grades, all_grades, k=3)
        if ndcg is not None:
            ndcgs.append(ndcg)

        for pick, reason in zip(run.picks, run.reasons, strict=True):
            grade = pool.grades.get(pick.book.isbn13, 0)
            total_picks += 1
            if reason.type == "llm":
                total_llm += 1
            if grade == 0:
                zero_picks += 1
                if reason.type == "llm":
                    forced_llm += 1
            elif grade == 2:
                rel2_picks += 1
                if reason.type == "llm":
                    rel2_llm += 1

        rank_latencies.append(run.rank_ms)
        explain_latencies.append(run.explain_ms)
        ai_latencies.append(run.rank_ms + run.explain_ms)
        costs.append(run.est_cost_usd)

        # 풀 안의 2점 도서들이 실제로 몇 위에 랭크되었는지 진단
        grade2_positions = [
            {
                "rank": idx,
                "isbn13": isbn,
                "d4l_title": pool.d4l_title_by_isbn.get(isbn, ""),
            }
            for idx, isbn in enumerate(run.ranked_isbns, start=1)
            if pool.grades.get(isbn) == 2
        ]
        per_scenario.append(
            {
                "id": run.scenario_id,
                "bucket": run.bucket,
                "pool_size": run.pool_size,
                "pool_grades": run.pool_grade_counts,
                "ndcg_at_3": round(ndcg, 4) if ndcg is not None else None,
                "ai_ms": run.rank_ms + run.explain_ms,
                "top3": [
                    {
                        "rank": idx,
                        "isbn13": p.book.isbn13,
                        "d4l_title": pool.d4l_title_by_isbn.get(p.book.isbn13, ""),
                        "score": round(p.score, 4) if p.score is not None else None,
                        "judge_grade": pool.grades.get(p.book.isbn13, 0),
                        "reason_type": r.type,
                    }
                    for idx, (p, r) in enumerate(zip(run.picks, run.reasons, strict=True), start=1)
                ],
                "grade2_in_pool": grade2_positions,
            }
        )

    n_runs = len(runs)
    return {
        "metrics": {
            "scenarios": n_runs,
            "pool_hit_rate": round(pool_has_2 / n_runs, 4) if n_runs else 0.0,
            "pool_hit_count": f"{pool_has_2}/{n_runs}",
            "ndcg_at_3": round(sum(ndcgs) / len(ndcgs), 4) if ndcgs else None,
            "hit_at_1_grade2": round(hit1_hits / hit_total, 4) if hit_total else None,
            "hit_at_3_grade2": round(hit3_hits / hit_total, 4) if hit_total else None,
            "forced_llm_rate": round(forced_llm / zero_picks, 4) if zero_picks else 0.0,
            "forced_llm_count": f"{forced_llm}/{zero_picks}",
            "grade2_llm_coverage": round(rel2_llm / rel2_picks, 4) if rel2_picks else None,
            "overall_llm_rate": round(total_llm / total_picks, 4) if total_picks else 0.0,
            "rank_ms_avg": round(sum(rank_latencies) / n_runs, 1) if n_runs else 0.0,
            "explain_ms_avg": round(sum(explain_latencies) / n_runs, 1) if n_runs else 0.0,
            "ai_ms_p50": _percentile(ai_latencies, 0.50),
            "ai_ms_p95": _percentile(ai_latencies, 0.95),
            "est_ai_cost_usd_avg": round(sum(costs) / n_runs, 6) if n_runs else 0.0,
        },
        "scenarios": per_scenario,
    }


async def run_session(
    scenarios: list[dict[str, Any]],
    *,
    judge_model: str,
    strategy_names: list[str],
    show_judge: bool,
) -> dict[str, Any]:
    pools, load_meta = await load_live_pools(scenarios)

    t_judge = time.monotonic()
    await asyncio.gather(*(judge_pool(pool, judge_model=judge_model) for pool in pools))
    judge_seconds = round(time.monotonic() - t_judge, 2)

    results_by_strategy: dict[str, Any] = {}
    sem = asyncio.Semaphore(3)

    async def _run_bounded(name: str, fn: StrategyFn, pool: ScenarioPool) -> StrategyRun:
        async with sem:
            try:
                return await fn(pool)
            except UpstreamUnavailable as exc:
                print(
                    f"[warn] strategy={name} scenario={pool.scenario_id} fallback: {exc}",
                    file=sys.stderr,
                )
                top3 = sorted(pool.filtered_books, key=lambda b: b.loan_count, reverse=True)[:3]
                picks = [Pick(book=b, score=None) for b in top3]
                reasons = [explain._template_reason(b.isbn13) for b in top3]
                return StrategyRun(
                    scenario_id=pool.scenario_id,
                    bucket=pool.bucket,
                    pool_size=len(pool.filtered_books),
                    pool_grade_counts=_pool_grade_counts(pool),
                    picks=picks,
                    reasons=reasons,
                    ranked_isbns=[b.isbn13 for b in top3],
                    rank_ms=10000,
                    explain_ms=0,
                    est_cost_usd=0.0,
                )

    for name in strategy_names:
        fn = STRATEGIES[name]
        runs = await asyncio.gather(*(_run_bounded(name, fn, pool) for pool in pools))
        results_by_strategy[name] = summarize_strategy(pools, list(runs))

    output: dict[str, Any] = {
        "session": {
            **load_meta,
            "judge_model": judge_model,
            "judge_seconds": judge_seconds,
            "strategies": strategy_names,
        },
        "results": results_by_strategy,
    }
    if show_judge:
        output["judge_calibration"] = [
            {
                "id": p.scenario_id,
                "bucket": p.bucket,
                "grade_2": [
                    {"isbn13": isbn, "d4l_title": p.d4l_title_by_isbn.get(isbn, "")}
                    for isbn, g in p.grades.items()
                    if g == 2
                ],
                "grade_1": [
                    {"isbn13": isbn, "d4l_title": p.d4l_title_by_isbn.get(isbn, "")}
                    for isbn, g in p.grades.items()
                    if g == 1
                ],
            }
            for p in pools
        ]
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="인메모리 라이브 평가 + LLM Judge")
    parser.add_argument("--scenarios", type=Path, default=_DEFAULT_SCENARIOS)
    parser.add_argument("--ids", default=None, help="실행할 시나리오 ID 쉼표 구분(예: live-01)")
    parser.add_argument("--judge-model", default=_DEFAULT_JUDGE_MODEL)
    parser.add_argument("--strategies", default="baseline", help="쉼표 구분 전략 목록")
    parser.add_argument("--show-judge", action="store_true", help="Judge 2점/1점 도서 목록 출력")
    args = parser.parse_args(argv)

    scenarios = json.loads(args.scenarios.read_text(encoding="utf-8"))
    if args.ids:
        wanted = {s.strip() for s in args.ids.split(",") if s.strip()}
        scenarios = [sc for sc in scenarios if sc["id"] in wanted]
        if not scenarios:
            print(f"No matching scenarios for --ids={args.ids}", file=sys.stderr)
            return 2

    strategy_names = [s.strip() for s in args.strategies.split(",") if s.strip()]
    unknown = [s for s in strategy_names if s not in STRATEGIES]
    if unknown:
        print(f"Unknown strategies: {unknown}. Available: {list(STRATEGIES)}", file=sys.stderr)
        return 2

    report = asyncio.run(
        run_session(
            scenarios,
            judge_model=args.judge_model,
            strategy_names=strategy_names,
            show_judge=args.show_judge,
        )
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
