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
    """책을 소장한 도서관 1곳."""

    name: str = Field(description="도서관 이름", examples=["서울특별시교육청정독도서관"])
    address: str = Field(description="도서관 주소", examples=["서울특별시 종로구 북촌로5길 48"])
    homepage: str | None = Field(
        description="도서관 홈페이지 URL. 없으면 `null`. 클릭 기록 `target=library`가 이동하는 곳",
        examples=["http://jdlib.sen.go.kr/"],
    )
    latitude: float | None = Field(
        description="위도(WGS84). 정보나루에 값이 없으면 `null`", examples=[37.5810398]
    )
    longitude: float | None = Field(
        description="경도(WGS84). 정보나루에 값이 없으면 `null`", examples=[126.982952]
    )
    loan_available: bool | None = Field(
        description=(
            "`baseDate` 기준 대출 가능 여부. `true`: 대출 가능, `false`: 소장했지만 대출 중, "
            "`null`: 이 도서관만 확인 실패(소장 정보는 유효)"
        ),
        examples=[True],
    )


class LibrariesResponse(CamelModel):
    """책 한 권의 주변 소장 도서관과 대출 가능 여부."""

    status: Literal["ok", "none", "unavailable"] = Field(
        description=(
            "`ok`: 소장 도서관 1곳 이상 / "
            "`none`: 이 동네에 소장 도서관 없음(`libraries`는 빈 배열) / "
            "`unavailable`: 정보나루 장애로 일시적으로 확인 불가(`libraries`는 빈 배열)"
        ),
        examples=["ok"],
    )
    base_date: date = Field(
        description=(
            "대출 가능 여부 기준일(YYYY-MM-DD, 한국 시간 기준 전날). "
            "정보나루가 하루 단위로 갱신하므로 실시간이 아니다. 화면에 '어제 기준'으로 표기"
        ),
        examples=["2026-12-03"],
    )
    libraries: list[LibraryItem] = Field(
        max_length=5, description="소장 도서관 0~5곳. 정보나루가 돌려준 순서"
    )
