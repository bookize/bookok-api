"""키즈 API 스키마(/api/kids/*). 자녀 정보는 아동 개인정보라 로그에 남기지 않는다."""

from datetime import date
from typing import Annotated, Self

from pydantic import StringConstraints, model_validator

from app.core.schema import CamelModel

ChildText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]


class ChildResponse(CamelModel):
    id: int
    name: str | None
    nickname: str | None
    birthdate: date | None
    gender: str | None
    preferred_topics: list[str] | None


class UpdateChildRequest(CamelModel):
    """보낸 필드만 고친다. 하나 이상 보내야 한다."""

    name: ChildText | None = None
    nickname: ChildText | None = None

    @model_validator(mode="after")
    def at_least_one(self) -> Self:
        if self.name is None and self.nickname is None:
            raise ValueError("name 또는 nickname이 필요하다")
        return self
