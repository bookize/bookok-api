"""피드백·클릭·프로필 요청 스키마. 응답 본문은 없다(204)."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator

from app.core.schema import CamelModel

Isbn13 = Annotated[str, Field(pattern=r"^\d{13}$")]

# 좋아요 / 이미 읽었어요 / 별로예요
Vote = Literal["like", "already_read", "dislike"]
# 이번 범위는 예스24 구매 링크만. 소장 도서관 링크 클릭은 제외한다.
ClickTarget = Literal["buy"]
Gender = Literal["female", "male", "none"]  # none: 선택 안 함
# 정보나루 연령 코드. 웹은 만 14세 이상만 받아 초등("8")은 없다(#36)
AgeGroup = Literal["14", "20", "30", "40", "50", "60"]
EMAIL_MAX_CHARS = 254
# 형식만 본다(실제 수신 가능 여부는 확인하지 않는다). 프런트 검사와 같은 기준.
EMAIL_PATTERN = r"^[^\s@]+@[^\s@]+\.[^\s@]+$"


class RecommendationFeedbackBody(CamelModel):
    isbn: Isbn13
    """그 추천에 있던 책의 ISBN-13"""
    vote: Vote
    """like: 좋아요, already_read: 이미 읽었어요, dislike: 별로예요"""


class RecommendationClickBody(CamelModel):
    isbn: Isbn13
    """누른 링크의 책. 그 추천에 있던 ISBN-13"""
    target: ClickTarget
    """buy: 예스24 구매 링크"""


class FeedbackRequest(CamelModel):
    request_id: UUID
    isbn: Isbn13
    vote: Vote


class ClickRequest(CamelModel):
    request_id: UUID
    isbn: Isbn13
    target: ClickTarget


class RecommendationProfileBody(CamelModel):
    gender: Gender = Field(description="`female`·`male`·`none`(선택 안 함)")
    age_group: AgeGroup = Field(description="정보나루 연령 코드. 14=청소년, 20~60=20대~60대 이상")
    email: Annotated[str, Field(max_length=EMAIL_MAX_CHARS, pattern=EMAIL_PATTERN)] | None = Field(
        default=None,
        description="앱 출시 안내를 받을 이메일(선택). 빈 문자열은 보내지 않은 것으로 본다. "
        "안내를 보낸 뒤 지운다",
    )

    @field_validator("email", mode="before")
    @classmethod
    def blank_email_is_none(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v.strip() if isinstance(v, str) else v
