"""보완 영역 처방: 학년대별 검색어, 처방 사유·코칭 문구, 예스24 보완 도서(키즈 Edge와 같은 문구).

- 예스24 검색어마다 20권을 받아 세트·문제집·표지 없는 책·이미 읽은 책을 빼고 3권을 고른다.
  Edge와 달리 키즈 분류(어린이·유아·초등·청소년) 도서만 고른다(키즈 앱 규칙)
- DB에는 ISBN만 저장한다(예스24 약관). 사유 문구는 응답할 때 영역으로 다시 만든다
- 예스24 장애면 그 검색어는 건너뛴다(도서 없이도 진단 결과는 저장한다)
"""

import asyncio
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass

from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.categories import is_kids_category

from .scoring import AREA_LABELS, norm_for

BOOK_COUNT = 3
SEARCH_PAGE_SIZE = 20

_SET = re.compile(
    r"전집|세트|\bset\b|전\s*\d+\s*권|\d+\s*권\s*(?:세트|전집)|\d+\s*[~\-]\s*\d+\s*권",
    re.IGNORECASE,
)
_WORKBOOK = re.compile(
    r"문제집|워크북|학습지|교재|기출(?:문제)?|해설집|단원평가|전과|자습서|백점|우공비|만점왕"
    r"|초등\s*\d-\d|독해력?\s*(?:훈련|평가|테스트)|받아쓰기|연습장|쓰기\s*노트|한자\s*급수"
)


@dataclass(frozen=True)
class Prescription:
    keywords: dict[str, tuple[str, str]]  # 학년대(toddler·lower·upper) → 검색어 2개
    reason: Callable[[str, str], str]  # (아이 이름, 학년 이름) → 처방 사유
    coaching_tip: str


PRESCRIPTIONS: dict[str, Prescription] = {
    "vocabulary": Prescription(
        {
            "toddler": ("유아 말놀이 그림책", "의성어 의태어 동화"),
            "lower": ("초등 저학년 어휘력 동화", "초등 속담 관용구 동화"),
            "upper": ("초등 고학년 어휘력 비문학", "초등 한자어 문해력"),
        },
        lambda name, grade: (
            f"{name}({grade})의 문맥 속 어휘 추론과 표현력을 풍부하게 확장해 주는"
            " 맞춤 처방 도서입니다."
        ),
        "책을 읽다 모르는 낱말이 나오면 바로 사전을 찾기보다 앞뒤 문장을 보고 뜻을 먼저 짐작해 보는"
        " '문맥 추리 놀이'를 해보세요.",
    ),
    "factual": Prescription(
        {
            "toddler": ("유아 자연관찰 그림책", "호기심 과학 그림책"),
            "lower": ("초등 저학년 과학 동화", "초등 저학년 지식 그림책"),
            "upper": ("초등 고학년 과학 비문학", "초등 역사 문화 교양"),
        },
        lambda name, grade: (
            f"{name}({grade})가 글의 핵심 정보와 육하원칙을 정확하게 파악하는 힘을"
            " 길러 주는 도서입니다."
        ),
        "한 장이나 한 단락을 읽은 뒤 '누가, 언제, 어디서, 무엇을 했을까?'를 한 문장으로 짧게 요약해"
        " 보는 대화를 나누어 보세요.",
    ),
    "inferential": Prescription(
        {
            "toddler": ("유아 감정 마음 그림책", "친구 우정 그림책"),
            "lower": ("초등 저학년 탐정 추리 동화", "초등 창작동화 마음"),
            "upper": ("초등 고학년 추리 동화", "초등 문학 성장 소설"),
        },
        lambda name, _grade: (
            f"등장인물의 숨겨진 속마음과 사건의 원인을 깊이 있게 추론하도록 돕는"
            f" {name} 맞춤 도서입니다."
        ),
        "이야기 중간에 책을 잠시 덮고 '만약 네가 주인공이라면 지금 어떤 기분이었을까? 다음에 어떻게"
        " 할까?'라고 질문해 주세요.",
    ),
    "critical": Prescription(
        {
            "toddler": ("유아 인성 생각 그림책", "배려 약속 그림책"),
            "lower": ("초등 저학년 철학 동화", "초등 생각 키우기 동화"),
            "upper": ("초등 고학년 어린이 철학 토론", "초등 사회 비판적 사고"),
        },
        lambda name, _grade: (
            f"글쓴이의 주장을 스스로 판단하고 자신만의 논리적인 생각을 세우도록 돕는 {name} 맞춤"
            " 도서입니다."
        ),
        "책을 다 읽은 뒤 '작가의 생각에 찬성하니, 아니면 다른 생각이 있니? 왜 그렇게 생각했어?'라고"
        " 아이의 근거를 물어봐 주세요.",
    ),
    "balanced": Prescription(
        {
            "toddler": ("유아 인기 그림책", "유아 창작 그림책"),
            "lower": ("초등 저학년 창작동화", "초등 저학년 그림책"),
            "upper": ("초등 고학년 창작동화", "초등 청소년 소설"),
        },
        lambda _name, grade: f"{grade} 아이가 흥미를 느끼며 다양한 글을 접해 볼 수 있는 도서예요.",
        "이번 결과에서는 영역별 차이가 뚜렷하지 않았어요. 아이가 좋아하는 책을 함께 읽고 이야기를"
        " 나누며 꾸준히 읽는 습관을 이어 가 보세요.",
    ),
}


def prescription_for(area: str) -> Prescription:
    return PRESCRIPTIONS.get(area, PRESCRIPTIONS["balanced"])


def grade_bucket(grade_level: int) -> str:
    return "toddler" if grade_level == 0 else "lower" if grade_level <= 2 else "upper"


def keywords_for(area: str, grade_level: int) -> list[str]:
    return list(prescription_for(area).keywords[grade_bucket(grade_level)])


def reason_for(area: str, child_name: str, grade_level: int) -> str:
    return prescription_for(area).reason(child_name, norm_for(grade_level).label)


def area_label(area: str) -> str:
    return AREA_LABELS.get(area, AREA_LABELS["balanced"])


def _usable(book: Yes24Book) -> bool:
    text = f"{book.title} {book.source_category}"
    return (
        bool(book.cover)
        and is_kids_category(book.source_category)
        and not _SET.search(text)
        and not _WORKBOOK.search(text)
    )


async def _search(query: str) -> list[Yes24Book]:
    try:
        return (await catalog.search(query, 1, SEARCH_PAGE_SIZE)).items
    except UpstreamUnavailable:
        return []


async def find_books(keywords: list[str], excluded_isbns: Collection[str]) -> list[str]:
    """보완 도서 ISBN 최대 3권. 검색어 순서대로 고른다."""
    results = await asyncio.gather(*(_search(q) for q in keywords))
    picked: list[str] = []
    for book in (b for items in results for b in items):
        if len(picked) >= BOOK_COUNT:
            break
        if book.isbn13 in picked or book.isbn13 in excluded_isbns or not _usable(book):
            continue
        picked.append(book.isbn13)
    return picked
