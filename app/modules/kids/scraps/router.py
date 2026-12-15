"""찜 API(/api/v1/kids/scraps). Cloud SQL 전환(`KIDS_CLOUDSQL_ENABLED`) 전에는 503.

찜은 회원 단위이고 공통 테이블(`public.book_scraps`)에 있다(08 문서 쟁점 A-3).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Response
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidField, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit
from app.modules.kids import store
from app.modules.kids.books import BookNotFound
from app.modules.kids.cursor import InvalidCursor

from . import service
from .schemas import ListScrapsQuery, ScrapListResponse

router = APIRouter(tags=["kids"], dependencies=[Depends(store.require_cloudsql)])

# 새 ISBN이면 예스24를 부르므로 회원당 분당 30회(메모리 기준, #54)
_ADD_LIMIT = Depends(user_rate_limit("kids_scraps_add", 30, 60))

_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소나 예스24를 쓸 수 없음"},
}

Isbn13 = Annotated[str, Path(pattern=r"^\d{13}$", description="ISBN-13")]


@router.get("/scraps", response_model=ScrapListResponse, responses=_COMMON, summary="내 찜 목록")
async def list_scraps(
    query: Annotated[ListScrapsQuery, Query()], user: CurrentUser
) -> ScrapListResponse:
    """찜한 시각 최신순. `isbn13`을 주면 그 책만(찜했는지 확인). 책 정보는 예스24에서 채운다."""
    try:
        page = await service.list_page(user.id, query)
    except InvalidCursor:
        raise InvalidField("cursor") from None
    return ScrapListResponse(items=await service.to_items(page.items), next_cursor=page.next_cursor)


@router.put(
    "/scraps/{isbn13}",
    status_code=204,
    response_class=Response,
    dependencies=[_ADD_LIMIT],
    responses={
        **_COMMON,
        404: {"model": ErrorResponse, "description": "예스24에 없는 ISBN(book_not_found)"},
        429: {"model": RateLimitedError, "description": "요청 제한(회원당 분당 30회)"},
    },
    summary="찜하기",
)
async def add_scrap(isbn13: Isbn13, user: CurrentUser) -> Response:
    """이미 찜한 책이어도 204다."""
    try:
        await service.add(user.id, isbn13)
    except BookNotFound:
        return JSONResponse(status_code=404, content={"error": "book_not_found"})
    return Response(status_code=204)


@router.delete(
    "/scraps/{isbn13}",
    status_code=204,
    response_class=Response,
    responses=_COMMON,
    summary="찜 해제",
)
async def remove_scrap(isbn13: Isbn13, user: CurrentUser) -> Response:
    """찜하지 않은 책이어도 204다."""
    await service.remove(user.id, isbn13)
    return Response(status_code=204)
