from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import StringConstraints

from app.core.client_ip import client_ip, ip_bucket
from app.core.deprecation import DeprecatedRoute
from app.core.errors import ErrorResponse, InvalidInputError, RateLimited
from app.core.ratelimit import RateLimiter

from . import service
from .schemas import BookDetailItem, BookListResponse, BookSearchResponse

# IP 하나가 1분에 부를 수 있는 도서 조회 합계. 예스24 한도(일 2만 회·초당 10회)는 계정 전체가
# 공유하므로 막아 둔다. 로그인 사용자 기준 제한은 #54에서 바꾼다.
RATE_LIMIT_PER_MINUTE = 60
_limiter = RateLimiter(RATE_LIMIT_PER_MINUTE, 60.0)


async def rate_limit(request: Request) -> None:
    if not _limiter.allow(ip_bucket(client_ip(request))):
        raise RateLimited


v1_router = APIRouter(prefix="/api/v1/books", dependencies=[Depends(rate_limit)])
legacy_router = APIRouter(
    prefix="/api/books",
    dependencies=[Depends(rate_limit)],
    route_class=DeprecatedRoute,
    include_in_schema=False,
)

_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    429: {"model": ErrorResponse, "description": "요청 제한 초과"},
    503: {"model": ErrorResponse, "description": "예스24 장애(`upstream_unavailable`)"},
}

SearchQuery = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    Query(description="검색어(앞뒤 공백 제거, 1~100자)", examples=["불편한 편의점"]),
]
PageQuery = Annotated[int, Query(ge=1, le=100, description="쪽 번호(1부터). 한 쪽에 10권")]
IsbnPath = Annotated[
    str,
    Path(
        pattern=r"^(\d{13}|\d{9}[\dXx])$",
        description="ISBN-13 또는 ISBN-10. 10자리는 13자리로 바꿔 조회한다",
        examples=["9791141691370"],
    ),
]


@v1_router.get(
    "",
    response_model=BookSearchResponse,
    tags=["도서"],
    summary="도서 검색",
    description="예스24에서 책을 검색한다. ISBN-13이 없는 상품은 결과에서 빠진다. 10분간 캐시한다.",
    responses=_RESPONSES,
)
@legacy_router.get("/search", response_model=BookSearchResponse)
async def search_books(q: SearchQuery, page: PageQuery = 1) -> BookSearchResponse:
    return await service.search(q, page)


# 선언 순서 주의: "/{isbn}"보다 먼저 두어야 "rankings"/"home"이 ISBN으로 해석되지 않는다.
@v1_router.get(
    "/rankings",
    response_model=BookListResponse,
    tags=["도서"],
    summary="홈 베스트셀러·신간",
    description=(
        "예스24 카테고리의 베스트셀러(`kind=bestseller`, 기본) 또는 신간(`kind=new`) 10권. "
        "1시간 캐시."
    ),
    responses=_RESPONSES,
)
@legacy_router.get("/home", response_model=BookListResponse)
async def home_books(
    kind: Annotated[Literal["bestseller", "new"], Query(description="목록 종류")] = "bestseller",
) -> BookListResponse:
    return await service.get_home(kind)


@v1_router.get(
    "/{isbn}",
    response_model=BookDetailItem,
    tags=["도서"],
    summary="도서 상세",
    description="ISBN으로 책 한 권의 정보(소개·목차 포함)를 돌려준다. 6시간 캐시.",
    responses={**_RESPONSES, 404: {"model": ErrorResponse, "description": "도서를 찾을 수 없음"}},
)
@legacy_router.get("/{isbn}", response_model=BookDetailItem)
async def get_book(isbn: IsbnPath) -> BookDetailItem | JSONResponse:
    detail = await service.get_detail(isbn)
    if detail is None:
        return JSONResponse(status_code=404, content={"error": "not_found"})
    return detail
