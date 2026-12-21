"""독서 성향 분석·4주 플랜의 프롬프트와 AI 응답 JSON 스키마(키즈 Edge 프롬프트 이전).

- 아이 이름은 보내지 않는다. `{아이}`로 부르게 하고 서버가 결과에서 바꾼다
- 독서 기록은 서버가 DB에서 만든 값이다. 부모 관찰 기록 원문은 AI에만 보내고 로그에 남기지 않는다
- 책 소개는 예스24 원문의 태그를 지우고 300자로 줄여 맥락으로만 쓴다(저장하지 않는다)
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.modules.kids.profile import PLACEHOLDER

from .schemas import ANALYSIS_SUBJECTS, CATEGORIES

INTRO_MAX = 300
OBSERVATION_MAX = 200
_TAG = re.compile(r"<[^>]*>")
_SPACES = re.compile(r"\s+")

# 키즈 독서 기록 관찰 문항(read_books의 observation 키) → AI에 보내는 이름
OBSERVATION_LABELS = {
    "interest": "흥미",
    "interaction": "상호작용",
    "decoding": "글자 읽기",
    "phonics": "소리와 글자",
    "fluency": "읽기 유창성",
    "independence": "혼자 읽기",
    "critical": "생각 표현",
    "vocabulary": "어휘",
    "advanced": "심화 활동",
    "preference": "선호",
}


@dataclass(frozen=True)
class BookLine:
    title: str
    category: str
    rating: int | None
    difficulty: str | None
    observations: list[tuple[str, str]]
    intro: str


def clean_intro(text: str | None) -> str:
    return _SPACES.sub(" ", _TAG.sub(" ", text or "")).strip()[:INTRO_MAX]


def observations(data: Any) -> list[tuple[str, str]]:
    if not isinstance(data, dict):
        return []
    return [
        (label, value.strip()[:OBSERVATION_MAX])
        for key, label in OBSERVATION_LABELS.items()
        if isinstance(value := data.get(key), str) and value.strip()
    ]


def _age_line(age: int | None) -> str:
    return f"만 {age}세" if age is not None else "알 수 없음"


ANALYSIS_SYSTEM = (
    "당신은 아동 독서 교육 전문가입니다. 부모님께 아이의 독서 성향을 객관적으로 분석해 드립니다."
    f" 아이는 반드시 '{PLACEHOLDER}'라고만 부르고 이름을 짐작하지 마세요. 항상 지정한 JSON으로만"
    " 답합니다."
)


def analysis_prompt(age: int | None, books: Sequence[BookLine]) -> str:
    lines = []
    for i, b in enumerate(books, 1):
        lines.append(f"{i}. {b.title} ({b.category or '분류 없음'})")
        lines.append(f"   - 별점: {b.rating or '미평가'}, 난이도: {b.difficulty or '미평가'}")
        if b.intro:
            lines.append(f"   - 책 소개: {b.intro}")
        for label, value in b.observations:
            lines.append(f"   - 부모 관찰({label}): {value}")
    return (
        f"## 아이 정보\n- 나이: {_age_line(age)}\n\n"
        "## 최근 읽은 책(최대 5권)\n" + "\n".join(lines) + "\n\n"
        "## 분석 가이드라인(엄격 준수)\n"
        "1. 사실에 기반하세요. '재미있어했다', '집중했다' 같은 내용은 부모 관찰에 적힌 경우에만"
        " 언급하고, 기록이 없으면 추측하지 마세요.\n"
        "2. 데이터가 부족하면 '현재 기록된 책으로는 알기 어렵습니다'라고 솔직하게 쓰세요.\n"
        "3. 읽은 책의 난이도와 주제가 나이에 적절한지 객관적으로 평가하세요.\n"
        "4. 관심을 보이는 주제가 있으면 다음 단계로 넓힐 방향을 제안하되,"
        " 책 제목은 지어내지 마세요.\n"
        "5. 의학·발달 진단 표현과 또래 비교는 쓰지 마세요.\n\n"
        "## 작성할 항목\n"
        "- summary: 따뜻하고 전문적인 해요체 마크다운 리포트. 과도한 칭찬보다 객관적인 코칭 위주,"
        " 핵심 단어는 **굵게**, 글머리 기호로 구조화(600자 내외)\n"
        f"- scores: {', '.join(ANALYSIS_SUBJECTS)} 각각 0~100 참고 점수(이 순서대로 5개)\n"
        "- keywords: 다음 독서를 넓힐 키워드 3개\n"
        f"- recommendedCategory: 독서 편식을 막거나 흥미를 넓힐 분야 하나({', '.join(CATEGORIES)}"
        " 중 정확히 하나)\n"
        "- coachingMessage: 부모님께 드리는 다정하고 구체적인 코칭 한 문장(100자 이내)"
    )


def _strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


_STRINGS = {"type": "array", "items": {"type": "string"}}

ANALYSIS_SCHEMA = _strict_object(
    {
        "summary": {"type": "string"},
        "scores": {
            "type": "array",
            "items": _strict_object(
                {
                    "subject": {"type": "string", "enum": list(ANALYSIS_SUBJECTS)},
                    "score": {"type": "integer"},
                }
            ),
        },
        "keywords": _STRINGS,
        "recommendedCategory": {"type": "string", "enum": list(CATEGORIES)},
        "coachingMessage": {"type": "string"},
    }
)


PLAN_SYSTEM = (
    "당신은 아동 독서 교육 전문가입니다. 아이에게 맞는 4주 독서 계획을 세웁니다."
    f" 아이는 반드시 '{PLACEHOLDER}'라고만 부르세요. 항상 지정한 JSON으로만 답합니다."
)


@dataclass(frozen=True)
class PlanStats:
    total: int
    monthly: int
    avg_difficulty: float
    avg_rating: float


def plan_prompt(
    age: int | None,
    stats: PlanStats,
    recent: Sequence[BookLine],
    keywords: Sequence[str],
    missing_genres: Sequence[str],
) -> str:
    books = "\n".join(
        f"- {b.title[:50]} ({(b.category or '장르 미상')[:20]}, 별점: {b.rating or '미평가'},"
        f" 난이도: {b.difficulty or '미평가'})"
        for b in recent
    )
    return (
        f"## 아이 정보\n- 나이: {_age_line(age)}\n"
        f"- 최근 읽은 책 수: {stats.total}권\n- 최근 한 달 독서량: {stats.monthly}권\n"
        f"- 평균 난이도: {stats.avg_difficulty:.1f} (1 쉬움, 2 적당, 3 어려움)\n"
        f"- 평균 별점: {stats.avg_rating:.1f}/5\n\n"
        f"## 읽은 책 목록(최근 10권)\n{books or '기록 없음'}\n\n"
        f"## AI 분석 키워드\n{', '.join(keywords) or '정보 없음'}\n\n"
        f"## 부족한 장르\n{', '.join(missing_genres) or '정보 없음'}\n\n"
        "## 지침\n"
        "1. 나이에 적합한 계획을 세우세요.\n"
        "2. 부족한 장르를 자연스럽게 포함해 균형 있는 독서를 유도하세요.\n"
        "3. 별점이 높았던 책 유형을 활용하고 난이도를 적절히 조절하세요.\n"
        "4. 독후 활동은 창의적이고 집에서 실행할 수 있어야 합니다.\n"
        "5. recommendedBooks에는 책 제목이 아니라 책 유형만 쓰세요(실제 제목을 지어내지 마세요).\n"
        "6. weeklyPlans는 1~4주 네 개, monthlyGoal은 4주 목표 권수(1~60)입니다.\n"
        "7. summary는 전체 계획 요약 2~3문장입니다."
    )


PLAN_SCHEMA = _strict_object(
    {
        "summary": {"type": "string"},
        "monthlyGoal": {"type": "integer"},
        "weeklyPlans": {
            "type": "array",
            "items": _strict_object(
                {
                    "week": {"type": "integer"},
                    "theme": {"type": "string"},
                    "goals": _STRINGS,
                    "recommendedBooks": {
                        "type": "array",
                        "items": _strict_object(
                            {
                                "genre": {"type": "string"},
                                "suggestion": {"type": "string"},
                                "reason": {"type": "string"},
                            }
                        ),
                    },
                    "activities": _STRINGS,
                }
            ),
        },
        "tips": _STRINGS,
        "strengthAreas": _STRINGS,
        "improvementAreas": _STRINGS,
    }
)
