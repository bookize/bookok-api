from typing import Annotated

from fastapi import APIRouter, Path, Query
from pydantic import AfterValidator

from app.core.errors import InvalidInputError
from app.integrations.data4library.regions import DTL_REGIONS

from . import service
from .schemas import LibrariesResponse

router = APIRouter(prefix="/api")


def _check_isbn13(isbn: str) -> str:
    """체크섬까지 본다.

    틀리면 정보나루가 isbnLengthErr를 줘 '일시적으로 확인 불가'로 보이기 때문이다.
    """
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(isbn[:12]))
    if (10 - total % 10) % 10 != int(isbn[12]):
        raise ValueError("invalid ISBN-13 checksum")
    return isbn


def _check_region(region: str) -> str:
    # 정보나루는 코드표에 없는 세부지역에도 오류 없이 빈 목록을 준다. 메시지에 입력값을 넣지 않는다.
    if region not in DTL_REGIONS:
        raise ValueError("unknown dtl_region")
    return region


Isbn13 = Annotated[str, Path(pattern=r"^[0-9]{13}$"), AfterValidator(_check_isbn13)]
DtlRegion = Annotated[
    str, Query(description="정보나루 세부지역 코드 5자리"), AfterValidator(_check_region)
]


@router.get(
    "/books/{isbn}/libraries",
    response_model=LibrariesResponse,
    responses={400: {"model": InvalidInputError, "description": "입력 검증 실패"}},
)
async def get_book_libraries(isbn: Isbn13, region: DtlRegion) -> LibrariesResponse:
    """소장 도서관 최대 5곳과 전날 기준 대출 가능 여부. 정보나루 장애도 200(status: unavailable)."""
    return await service.get_libraries(isbn, region)
