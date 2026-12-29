"""자녀 독서 목표 API 스키마.

경로는 /api/v1/kids/children/{childId}/reading-goals와 /api/v1/kids/reading-goals/{goalId}다.

목표는 기간(주간·월간)과 권수다. 진행률은 앱이 `readCount / targetBooks`로 계산한다. `readCount`는
그 기간(한국 날짜, 시작·끝 포함)에 그 자녀가 기록한 독서 기록 수(챌린지 포함)다.
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BeforeValidator, Field, model_validator

from app.core.schema import CamelModel

GoalType = Literal["weekly", "monthly"]
# 기간 길이 상한(일, 시작·끝 포함)
MAX_DAYS: dict[str, int] = {"weekly": 7, "monthly": 31}
MAX_TARGET_BOOKS = 100


def _strict_int(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("정수여야 합니다.")
    return value


def _strict_iso_date(value: Any) -> Any:
    if not (isinstance(value, str) and len(value) == 10 and value[4] == value[7] == "-"):
        raise ValueError("날짜 형식이 올바르지 않습니다.")
    return value


TargetBooks = Annotated[int, BeforeValidator(_strict_int), Field(ge=1, le=MAX_TARGET_BOOKS)]
IsoDate = Annotated[date, BeforeValidator(_strict_iso_date)]


def period_error(goal_type: str, start: date, end: date) -> str | None:
    """기간이 맞지 않으면 문제 필드(`endDate`), 맞으면 None."""
    if end < start or (end - start).days + 1 > MAX_DAYS[goal_type]:
        return "endDate"
    return None


class CreateGoalRequest(CamelModel):
    """기간은 주간 7일, 월간 31일 이내(시작·끝 포함)."""

    goal_type: GoalType
    target_books: TargetBooks
    start_date: IsoDate
    end_date: IsoDate

    @model_validator(mode="after")
    def check_period(self) -> Self:
        if period_error(self.goal_type, self.start_date, self.end_date):
            raise ValueError("기간이 올바르지 않습니다.")
        return self


class UpdateGoalRequest(CamelModel):
    """보낸 필드만 고친다(null 불가, 하나 이상). 기간은 고친 뒤 값으로 다시 검사한다."""

    goal_type: GoalType | None = None
    target_books: TargetBooks | None = None
    start_date: IsoDate | None = None
    end_date: IsoDate | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("고칠 필드가 하나 이상 필요하다")
        if any(getattr(self, f) is None for f in self.model_fields_set):
            raise ValueError("null로 지울 수 없다")
        return self

    def changes(self) -> dict[str, Any]:
        return self.model_dump(include=self.model_fields_set)


class ListGoalsQuery(CamelModel):
    active: bool | None = None
    """주면 진행 중(true)이나 끝낸(false) 목표만"""


class GoalItem(CamelModel):
    id: UUID
    child_id: int
    goal_type: GoalType
    target_books: int
    start_date: date
    end_date: date
    is_active: bool
    read_count: int
    """그 기간(한국 날짜, 시작·끝 포함)에 이 자녀가 기록한 수(챌린지 포함). 진행률은 앱이
    `readCount / targetBooks`로 계산한다"""
    created_at: datetime | None


class GoalListResponse(CamelModel):
    items: list[GoalItem]
