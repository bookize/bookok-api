"""5단계 추천 이유 생성·검사 (BE-3)."""

import json
import logging
import re
from typing import Any

from app.integrations.llm import client as llm_client

from ._text import INTRO_MAX_CHARS, TOC_MAX_CHARS, clean_text, normalize_whitespace, truncate
from .schemas import CONCERN_MAX_CHARS, Book, Pick, Reason

TEMPLATE_REASON = "고민과 관련된 검색 결과에서 고른 책입니다."
MIN_REASON_CHARS = 15
MAX_REASON_CHARS = 300
REASON_MAX_TOKENS = 1500  # 3권 x 300자 + JSON. 잘리면 전부 template이 된다
# llm_rerank fit 스케일(0->0.0, 1->0.3, 2->0.7, 3->1.0) 기준 fit>=2만 LLM 이유 생성.
# 실데이터 실험(docs/08-quality-experiments.md) R2·R3 기준 보정값.
MIN_RELEVANCE_SCORE = 0.65

log = logging.getLogger(__name__)

_NUMBER_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_QUOTED_RE = re.compile(
    r"『([^』]+)』|《([^》]+)》|「([^」]+)」|〈([^〉]+)〉|<([^<>]{2,})>|\"([^\"]+)\""
    r"|(?:^|(?<=[\s(\[]))'([^'\n]{2,})'(?=$|[\s.,!?;:)\]'\"은는이가을를의에와과도만처로])"
)
_ENGLISH_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9.+&'-]{1,}")
_ORG_AWARD_RE = re.compile(
    r"([가-힣]{2,}(?:대학교|대학원|연구소|연구원|문학상|노벨상|퓰리처상|부커상))"
    r"(?=$|[\s.,!?;:'\"」』》〉에의로와과을를은는이가도만])"
)
_PERSON_TITLE_RE = re.compile(
    r"([가-힣]{2,4})\s+(?:저자|교수|박사|작가|철학자|심리학자|전문의|대표|회장|대통령)"
    r"(?=$|[\s.,!?;:에의로와과을를은는이가도만])"
)
_DISMISSIVE_PHRASES = (
    "추천하지 않",
    "관련이 적",
    "관련이 없",
    "직접적인 도움을 주지",
    "도움이 되지 않",
    "연관은 적",
    "연관성이 적",
    "연관성이 낮",
    "관련성이 적",
    "관련성이 낮",
    "포함되어 있지 않",
)
_HALLUCINATION_KEYWORDS = (
    "노벨문학상",
    "퓰리처상",
    "부커상",
    "베스트셀러",
    "스테디셀러",
    "밀리언셀러",
)
_NON_PERSON_MODIFIERS = {
    "이",
    "그",
    "해당",
    "국내",
    "해외",
    "유명",
    "유명한",
    "많은",
    "여러",
    "다른",
    "세계적",
    "대표적",
    "전문",
    "현직",
    "전직",
    "베스트셀러",
    "한국",
    "미국",
    "일본",
    "젊은",
    "신인",
    "공동",
    "원작",
    "현역",
    "고대",
    "근대",
    "현대",
    "중세",
    "동양",
    "서양",
    "정신과",
    "신경과",
    "소아과",
    "내과",
    "외과",
    "베테랑",
    "중견",
    "초보",
    "선배",
    "후배",
    "원로",
}

_SYSTEM_PROMPT = (
    "당신은 도서 추천 서비스의 추천 이유 작성기입니다.\n"
    "반드시 아래 규칙을 지켜 JSON 형식으로만 응답하세요.\n"
    "1. 사용자의 고민과 제공된 책 정보(제목, 저자, 출판사, 소개, 목차, 쪽수)에만 "
    "근거해 각 책의 추천 이유를 작성합니다.\n"
    "2. 제공되지 않은 인물, 기관, 대학, 지명, 다른 작품명, 수상 이력, 판매량, 숫자, "
    "연령대(예: 20대, 30대), 통계를 절대 지어내지 마세요.\n"
    "3. '추천하지 않습니다', '관련이 적습니다', '도움이 되지 않습니다' 같은 "
    "부정·거절 표현을 쓰지 말고, 제공된 책 정보 중 고민과 이어지는 관점을 "
    "중립적이고 정중하게 서술하세요.\n"
    "4. 문체는 정중한 합니다체 2~3문장, 공백 포함 300자를 넘지 않게 작성합니다.\n"
    "5. 책마다 제공된 `isbn13`을 정확히 그대로 반환하세요."
)

_REASONS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reasons": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "isbn13": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["isbn13", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["reasons"],
    "additionalProperties": False,
}


def _extract_numbers(text: str) -> set[str]:
    return {m.group(0).replace(",", "") for m in _NUMBER_RE.finditer(text)}


def _build_source_text(concern: str, book: Book) -> str:
    parts = [
        normalize_whitespace(concern),
        clean_text(book.title),
        clean_text(book.author),
        clean_text(book.publisher),
        clean_text(book.intro),
        clean_text(book.toc),
    ]
    if book.pages is not None:
        parts.append(str(book.pages))
    return "\n".join(part for part in parts if part)


def verify_reason(reason: str, concern: str, book: Book) -> bool:
    """추천 이유가 입력(고민·책 정보)에 없는 고유명사·숫자를 포함하지 않는지 검사한다."""
    cleaned = clean_text(reason)
    if not (MIN_REASON_CHARS <= len(cleaned) <= MAX_REASON_CHARS):
        return False

    if any(phrase in cleaned for phrase in _DISMISSIVE_PHRASES):
        return False

    source_text = _build_source_text(concern, book)
    source_lower = source_text.lower()
    source_compact = re.sub(r"\s+", "", source_lower)
    reason_compact = re.sub(r"\s+", "", cleaned.lower())

    source_numbers = _extract_numbers(source_text)
    if not _extract_numbers(cleaned).issubset(source_numbers):
        return False

    for match in _QUOTED_RE.finditer(cleaned):
        quoted = next((group for group in match.groups() if group), "")
        quoted_compact = re.sub(r"\s+", "", quoted.lower())
        if len(quoted_compact) >= 2 and quoted_compact not in source_compact:
            return False

    for match in _ENGLISH_TOKEN_RE.finditer(cleaned):
        token = match.group(0).rstrip(".,'\"-")
        if len(token) < 2:
            continue
        token_lower = token.lower()
        token_compact = re.sub(r"\s+", "", token_lower)
        if token_lower not in source_lower and token_compact not in source_compact:
            return False

    for match in _ORG_AWARD_RE.finditer(cleaned):
        term = match.group(1)
        if term not in source_compact:
            return False

    for keyword in _HALLUCINATION_KEYWORDS:
        if keyword in reason_compact and keyword not in source_compact:
            return False

    for match in _PERSON_TITLE_RE.finditer(cleaned):
        name = match.group(1)
        if (
            name not in _NON_PERSON_MODIFIERS
            and not name.endswith(("한", "적", "과", "의"))
            and name not in source_compact
        ):
            return False

    return True


def _build_user_prompt(concern: str, picks: list[Pick]) -> str:
    payload = {
        "concern": truncate(normalize_whitespace(concern), CONCERN_MAX_CHARS),
        "books": [
            {
                "isbn13": p.book.isbn13,
                "title": clean_text(p.book.title),
                "author": clean_text(p.book.author),
                "publisher": clean_text(p.book.publisher),
                "intro": truncate(clean_text(p.book.intro), INTRO_MAX_CHARS),
                "toc": truncate(clean_text(p.book.toc), TOC_MAX_CHARS),
                "pages": p.book.pages,
            }
            for p in picks
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


def _wants_llm(pick: Pick) -> bool:
    """임베딩 순위가 있고 고민과 충분히 가까운 책만 LLM 이유를 만든다."""
    return pick.score is not None and pick.score >= MIN_RELEVANCE_SCORE


def _template_reason(isbn13: str) -> Reason:
    return Reason(isbn13=isbn13, text=TEMPLATE_REASON, type="template")


async def explain(concern: str, picks: list[Pick]) -> list[Reason]:
    """책마다 고민과 연결한 추천 이유를 만든다. picks와 같은 순서로 돌려준다.

    예외를 던지지 않는다. LLM 실패, 검사 실패(입력에 없는 고유명사·숫자, 부정 표현),
    유사도가 MIN_RELEVANCE_SCORE 미만인 책은 type="template" 문장으로 바꾼다.
    """
    if not picks:
        return []

    llm_targets = [p for p in picks if _wants_llm(p)]
    if not llm_targets:
        return [_template_reason(p.book.isbn13) for p in picks]

    reason_by_isbn: dict[str, str] = {}
    try:
        data = await llm_client.chat_json(
            _SYSTEM_PROMPT,
            _build_user_prompt(concern, llm_targets),
            json_schema=_REASONS_JSON_SCHEMA,
            schema_name="book_reasons",
            max_tokens=REASON_MAX_TOKENS,
        )
        raw_items = data.get("reasons")
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                isbn = item.get("isbn13")
                text = item.get("reason")
                if isinstance(isbn, str) and isinstance(text, str) and isbn not in reason_by_isbn:
                    reason_by_isbn[isbn] = text
    except Exception as exc:
        log.warning("explain_failed error=%s", type(exc).__name__)
        return [_template_reason(p.book.isbn13) for p in picks]

    results: list[Reason] = []
    for pick in picks:
        if not _wants_llm(pick):
            results.append(_template_reason(pick.book.isbn13))
            continue

        raw_reason = reason_by_isbn.get(pick.book.isbn13)
        if raw_reason is not None and verify_reason(raw_reason, concern, pick.book):
            results.append(
                Reason(
                    isbn13=pick.book.isbn13,
                    text=clean_text(raw_reason),
                    type="llm",
                )
            )
        else:
            results.append(_template_reason(pick.book.isbn13))

    return results
