"""피드백·클릭 요청 스키마. 응답 본문은 없다(204)."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.core.schema import CamelModel

Isbn13 = Annotated[str, Field(pattern=r"^\d{13}$")]

# 좋아요 / 이미 읽었어요 / 별로예요
Vote = Literal["like", "already_read", "dislike"]
# 이번 범위는 예스24 구매 링크만. 소장 도서관 링크 클릭은 제외한다.
ClickTarget = Literal["buy"]


class RecommendationFeedbackBody(CamelModel):
    isbn: Isbn13
    vote: Vote


class RecommendationClickBody(CamelModel):
    isbn: Isbn13
    target: ClickTarget


class FeedbackRequest(CamelModel):
    request_id: UUID
    isbn: Isbn13
    vote: Vote


class ClickRequest(CamelModel):
    request_id: UUID
    isbn: Isbn13
    target: ClickTarget
