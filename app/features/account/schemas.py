"""계정 공통 API 스키마(/api/me). 세 클라이언트(웹, 키즈 앱, 성인 앱)가 같은 API를 부른다."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.core.schema import CamelModel

ConsentType = Literal["terms", "privacy", "age14", "marketing", "concern_ai", "kids_terms"]
AppName = Literal["kids", "adult", "web"]
Nickname = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]


class MeResponse(CamelModel):
    id: UUID
    nickname: str | None
    auth_provider: str
    created_at: datetime


class UpdateMeRequest(CamelModel):
    nickname: Nickname


class ConsentRequest(CamelModel):
    consent_type: ConsentType
    version: Annotated[str, Field(min_length=1, max_length=50)]
    app: AppName


class ConsentResponse(CamelModel):
    consent_type: ConsentType
    version: str
    app: AppName
    agreed_at: datetime
    withdrawn_at: datetime | None
