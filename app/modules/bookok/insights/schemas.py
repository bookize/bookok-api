"""AI 인사이트 계약(`POST /api/v1/reading-records/insight`, 이슈 #127). 결과는 저장하지 않는다."""

from typing import Annotated, Any

from pydantic import AfterValidator, BeforeValidator, Field, JsonValue

from app.core.categories import CATEGORIES, CATEGORY_CODES
from app.core.schema import CamelModel

CONCERN_MAX_LENGTH = 500
_CATEGORY_ENUM: list[JsonValue] = [c.code for c in CATEGORIES]


def _strip(value: Any) -> Any:
    """문자열이면 앞뒤 공백을 자른다. 문자열이 아니면 그대로 두어 타입 검증이 거부한다."""
    return value.strip() if isinstance(value, str) else value


def _blank_as_none(value: Any) -> Any:
    return value.strip() or None if isinstance(value, str) else value


def _known_category(value: str) -> str:
    if value not in CATEGORY_CODES:
        raise ValueError("알 수 없는 카테고리입니다.")
    return value


class InsightRequest(CamelModel):
    concern: Annotated[
        Annotated[str, Field(max_length=CONCERN_MAX_LENGTH)] | None,
        BeforeValidator(_blank_as_none),
        Field(
            description=f"요즘 고민(최대 {CONCERN_MAX_LENGTH}자). 공백뿐이면 없는 것으로 본다. "
            "외부 AI로 보내고 저장하지 않는다",
            examples=["퇴근하면 책 읽을 힘이 없어요"],
        ),
    ] = None


Text = Annotated[str, BeforeValidator(_strip), Field(min_length=1)]


class ReadingInsight(CamelModel):
    headline: Text = Field(description="한 줄 요약(대략 30자)")
    summary: Text = Field(description="독서 습관 요약(2~3문장)")
    suggested_category: Annotated[
        str,
        AfterValidator(_known_category),
        Field(
            description="다음에 읽을 분야. 표준 카테고리 코드(`GET /api/v1/categories`)",
            json_schema_extra={"enum": _CATEGORY_ENUM},
        ),
    ]
    detailed_report: Text = Field(description="자세한 리포트(일반 글, 대략 500자)")
    recommended_prompt: Text = Field(
        description="AI 사서에게 이어서 물어볼 말. 회원이 쓰는 말투의 한 문장"
    )
