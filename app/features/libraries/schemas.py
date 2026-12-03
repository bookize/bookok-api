"""소장 조회 계약 (담당 TBD). 호출 규칙은 docs/05-roles.md.

내부 타입(Library, Holding)은 snake_case, API 스키마만 CamelModel.
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from app.core.schema import CamelModel


class Library(BaseModel):
    """정보나루 libSrchByBook lib 1건."""

    lib_code: str
    name: str  # libName
    address: str
    homepage: str | None = None
    latitude: float | None = None  # 정보나루는 문자열로 줌, 빈 값이면 None
    longitude: float | None = None


class Holding(BaseModel):
    library: Library
    loan_available: bool | None = None  # bookExist, 확인 실패면 None


# ---- API 스키마 (docs/03-api-spec.md '소장 도서관') ----


class LibraryItem(CamelModel):
    name: str
    address: str
    homepage: str | None
    latitude: float | None
    longitude: float | None
    loan_available: bool | None  # base_date 기준, 확인 실패면 None


class LibrariesResponse(CamelModel):
    status: Literal["ok", "none", "unavailable"]  # none: 소장처 없음, unavailable: 정보나루 장애
    base_date: date  # 대출 가능 여부 기준일(전날, 정보나루 갱신 주기)
    libraries: list[LibraryItem] = Field(max_length=5)
