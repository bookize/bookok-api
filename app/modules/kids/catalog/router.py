"""키즈 도서 검색·상세·홈 목록(/api/v1/kids/books). `KIDS_CLOUDSQL_ENABLED` 전에는 503.

DB는 쓰지 않지만 다른 키즈 API와 함께 켜고 끈다(운영 중인 키즈 앱은 아직 Edge 함수를 쓴다).
키즈 분류(어린이·유아·초등·청소년) 도서만 내린다. 옛 `ensure_book` RPC는 독서 기록·찜 등록이
`isbn13`만 받아 서버에서 처리하므로(`kids/books.py`) 따로 두지 않는다.

비로그인 홈에서도 보이도록 로그인을 요구하지 않는다(#133). 회원 데이터를 읽거나 내리는 기능은
여기에 두지 않는다. App Check는 다른 키즈 API와 같이 걸린다(`kids/router.py`).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import StringConstraints

from app.core.client_ip import client_ip, ip_bucket
from app.core.errors import ErrorResponse, InvalidInputError, RateLimitedError
from app.core.ratelimit import UserLimit
from app.modules.kids import store

from . import service
from .schemas import (
    AgeGroup,
    KidsBookDetail,
    KidsBookListResponse,
    KidsBookSearchResponse,
    ListKind,
)

# 예스24 한도(일 2만 회·초당 10회)는 계정 전체가 공유한다. 세 경로가 IP당 분당 60회를 나눠 쓴다
# (공통 도서 API와 같은 값, 카운터는 따로). 로그인 여부와 관계없이 IP로 센다
RATE_LIMIT_PER_MINUTE = 60
_limiter = UserLimit(RATE_LIMIT_PER_MINUTE, 60.0)


async def rate_limit(request: Request) -> None:
    _limiter.acquire(ip_bucket(client_ip(request)))


router = APIRouter(
    tags=["kids"],
    dependencies=[
        Depends(store.require_cloudsql),
        Depends(rate_limit),
    ],
)

_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "App Check 토큰이 없거나 잘못됨(검사를 켠 경우)"},
    403: {"model": ErrorResponse, "description": "허용되지 않은 앱"},
    429: {"model": RateLimitedError, "description": "요청 제한(IP당 분당 60회)"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소가 꺼져 있거나 예스24 장애"},
}

SearchQuery = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    Query(description="검색어(앞뒤 공백 제거, 1~100자)", examples=["공룡"]),
]
PageQuery = Annotated[
    int, Query(ge=1, le=service.MAX_SEARCH_PAGE, description="쪽 번호(1부터). 예스24 50권 단위")
]
IsbnPath = Annotated[
    str,
    Path(
        pattern=r"^(\d{13}|\d{9}[\dXx])$",
        description="ISBN-13 또는 ISBN-10. 10자리는 13자리로 바꿔 조회한다",
    ),
]


@router.get(
    "/books",
    response_model=KidsBookSearchResponse,
    responses=_COMMON,
    summary="키즈 도서 검색",
)
async def search_books(q: SearchQuery, page: PageQuery = 1) -> KidsBookSearchResponse:
    """예스24 검색 한 쪽(50권)에서 키즈 분류 도서만 돌려준다. 10분 캐시.

    거른 뒤라 한 쪽의 권수가 0~50권으로 달라진다. 전체 건수 대신 `hasNext`로 다음 쪽을 부른다.
    """
    return await service.search(q, page)


# 선언 순서 주의: "/books/{isbn}"보다 먼저 두어야 "rankings"가 ISBN으로 해석되지 않는다.
@router.get(
    "/books/rankings",
    response_model=KidsBookListResponse,
    responses=_COMMON,
    summary="키즈 홈 베스트셀러·신간",
)
async def book_rankings(
    kind: Annotated[ListKind, Query(description="목록 종류")] = "bestseller",
    age: Annotated[
        AgeGroup,
        Query(
            description="`child` 어린이, `toddler` 유아, `age_0_3` 0~3세, `age_4_6` 4~6세,"
            " `grade_1_2` 초등 1~2학년, `grade_5_6` 초등 5~6학년"
        ),
    ] = "child",
) -> KidsBookListResponse:
    """예스24 어린이·유아 카테고리의 베스트셀러 또는 신간 최대 20권. 1시간 캐시."""
    return await service.get_rankings(kind, age)


@router.get(
    "/books/{isbn}",
    response_model=KidsBookDetail,
    responses={
        **_COMMON,
        404: {"model": ErrorResponse, "description": "없는 책이거나 키즈 분류가 아님(not_found)"},
    },
    summary="키즈 도서 상세",
)
async def get_book(isbn: IsbnPath) -> KidsBookDetail | JSONResponse:
    """책 한 권(소개·목차 포함). 키즈 분류가 아니면 없는 책과 같이 404. 6시간 캐시."""
    detail = await service.get_detail(isbn)
    if detail is None:
        return JSONResponse(status_code=404, content={"error": "not_found"})
    return detail
