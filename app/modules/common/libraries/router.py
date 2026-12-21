from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import AfterValidator

from app.core.client_ip import client_ip, ip_bucket
from app.core.deprecation import DeprecatedRoute
from app.core.errors import ErrorResponse, InvalidInputError, RateLimited
from app.core.ratelimit import RateLimiter
from app.integrations.data4library.regions import DTL_REGIONS

from . import service
from .schemas import LibrariesResponse

# IP 하나가 1분에 부를 수 있는 소장 조회 합계. 캐시 미스당 정보나루를 최대 6회 호출한다.
RATE_LIMIT_PER_MINUTE = 30
_limiter = RateLimiter(RATE_LIMIT_PER_MINUTE, 60.0)


async def rate_limit(request: Request) -> None:
    if not _limiter.allow(ip_bucket(client_ip(request))):
        raise RateLimited


v1_router = APIRouter(prefix="/api/v1", dependencies=[Depends(rate_limit)])
legacy_router = APIRouter(
    prefix="/api",
    dependencies=[Depends(rate_limit)],
    route_class=DeprecatedRoute,
    include_in_schema=False,
)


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


Isbn13 = Annotated[
    str,
    Path(
        pattern=r"^[0-9]{13}$",
        description="ISBN-13(숫자 13자리, 체크섬 검사). 추천 결과 `items[].isbn`을 그대로 쓴다",
        examples=["9791162544327"],
    ),
    AfterValidator(_check_isbn13),
]
DtlRegion = Annotated[
    str,
    Query(
        description=(
            "정보나루 세부지역 코드 5자리(`dtl_region`). 매뉴얼 v20260620 코드표에 있는 값만 "
            "받는다(예: `11010` 서울 종로구, `11230` 서울 강남구). 로그에 남기지 않는다"
        ),
        examples=["11010"],
    ),
    AfterValidator(_check_region),
]

_LIB = {
    "name": "서울특별시교육청정독도서관",
    "address": "서울특별시 종로구 북촌로5길 48",
    "homepage": "http://jdlib.sen.go.kr/",
    "latitude": 37.5810398,
    "longitude": 126.982952,
    "loanAvailable": True,
}
_OK_EXAMPLES = {
    "ok": {
        "summary": "소장 도서관 있음",
        "value": {
            "status": "ok",
            "baseDate": "2026-12-03",
            "libraries": [
                _LIB,
                {
                    **_LIB,
                    "name": "서울특별시교육청종로도서관",
                    "address": "서울특별시 종로구 사직로9길 15-14",
                    "homepage": "http://jnlib.sen.go.kr/",
                    "latitude": 37.5764744,
                    "longitude": 126.966457,
                    "loanAvailable": False,
                },
            ],
        },
    },
    "partial": {
        "summary": "일부 도서관 대출 여부 확인 실패",
        "value": {
            "status": "ok",
            "baseDate": "2026-12-03",
            "libraries": [{**_LIB, "loanAvailable": None}],
        },
    },
    "none": {
        "summary": "이 동네에 소장 도서관 없음",
        "value": {"status": "none", "baseDate": "2026-12-03", "libraries": []},
    },
    "unavailable": {
        "summary": "정보나루 장애(일시적으로 확인 불가)",
        "value": {"status": "unavailable", "baseDate": "2026-12-03", "libraries": []},
    },
}
_BAD_EXAMPLES = {
    "region": {
        "summary": "코드표에 없는 동네 코드",
        "value": {"error": "invalid_input", "field": "region"},
    },
    "isbn": {
        "summary": "13자리가 아니거나 체크섬이 틀린 ISBN",
        "value": {"error": "invalid_input", "field": "isbn"},
    },
}

_DESCRIPTION = """\
추천 결과의 책 한 권에 대해, 사용자가 입력한 동네 근처에서 그 책을 소장한 도서관(최대 5곳)과
각 도서관의 대출 가능 여부를 돌려준다.

**호출 시점**: 동네를 입력했고 사용자가 책의 '소장 도서관'을 펼칠 때만 부른다.
책 한 권당 정보나루를 최대 6회(`libSrchByBook` 1회 + `bookExist` 최대 5회) 호출하므로,
추천 3권을 미리 일괄 조회하지 않는다.

**상태별 화면**
- `ok`: 도서관 목록과 대출 가능 여부를 '어제 기준'으로 표시.
  `loanAvailable`이 `null`인 도서관은 '확인 불가'로 표시
- `none`: "내 주변 도서관 확인" 안내
- `unavailable`: '일시적으로 확인 불가'. 정보나루 장애도 오류가 아니라 200으로 온다

**오류**: 잘못된 `isbn`·`region`은 400 `{"error": "invalid_input", "field": ...}`.
"""


@v1_router.get(
    "/books/{isbn}/libraries",
    response_model=LibrariesResponse,
    tags=["소장 도서관"],
    summary="주변 도서관 소장·대출 가능 여부",
    description=_DESCRIPTION,
    response_description="소장 도서관 목록. 정보나루 장애도 200(`status: unavailable`)",
    responses={
        200: {"content": {"application/json": {"examples": _OK_EXAMPLES}}},
        400: {
            "model": InvalidInputError,
            "description": "입력 검증 실패(`field`: `isbn` 또는 `region`)",
            "content": {"application/json": {"examples": _BAD_EXAMPLES}},
        },
        429: {"model": ErrorResponse, "description": "요청 제한 초과"},
    },
)
@legacy_router.get("/books/{isbn}/libraries", response_model=LibrariesResponse)
async def get_book_libraries(isbn: Isbn13, region: DtlRegion) -> LibrariesResponse:
    return await service.get_libraries(isbn, region)
