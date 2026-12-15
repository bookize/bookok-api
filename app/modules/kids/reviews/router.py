"""서평 API(/api/v1/kids/books/{isbn13}/reviews).

Cloud SQL 전환(`KIDS_CLOUDSQL_ENABLED`) 전에는 503.

서평 수정·삭제는 키즈 앱에 화면이 없어 두지 않는다. 서평 본문은 로그에 남기지 않는다.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidField, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit
from app.modules.kids import store
from app.modules.kids.books import BookNotFound
from app.modules.kids.cursor import InvalidCursor

from . import service
from .repository import AlreadyReviewed
from .schemas import CreateReviewRequest, ListReviewsQuery, ReviewItem, ReviewListResponse

router = APIRouter(tags=["kids"], dependencies=[Depends(store.require_cloudsql)])

# 새 ISBN이면 예스24를 부르므로 회원당 분당 30회(메모리 기준, #54)
_CREATE_LIMIT = Depends(user_rate_limit("kids_reviews_create", 30, 60))

_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소나 예스24를 쓸 수 없음"},
}

Isbn13 = Annotated[str, Path(pattern=r"^\d{13}$", description="ISBN-13")]


@router.get(
    "/books/{isbn13}/reviews",
    response_model=ReviewListResponse,
    responses=_COMMON,
    summary="책 서평 목록",
)
async def list_reviews(
    isbn13: Isbn13, query: Annotated[ListReviewsQuery, Query()], user: CurrentUser
) -> ReviewListResponse:
    """모든 회원의 서평, 최신순. 평균·권수·평점별 수는 이 책의 서평 전체 기준이다."""
    try:
        return await service.list_reviews(user.id, isbn13, query)
    except InvalidCursor:
        raise InvalidField("cursor") from None


@router.post(
    "/books/{isbn13}/reviews",
    status_code=201,
    response_model=ReviewItem,
    dependencies=[_CREATE_LIMIT],
    responses={
        **_COMMON,
        404: {"model": ErrorResponse, "description": "예스24에 없는 ISBN(book_not_found)"},
        409: {"model": ErrorResponse, "description": "이 책에 이미 서평을 씀(already_reviewed)"},
        429: {"model": RateLimitedError, "description": "요청 제한(회원당 분당 30회)"},
    },
    summary="서평 쓰기",
)
async def create_review(
    isbn13: Isbn13, req: CreateReviewRequest, user: CurrentUser
) -> ReviewItem | JSONResponse:
    """회원당 같은 책에 한 편. 모든 회원에게 닉네임과 함께 공개된다."""
    try:
        return await service.create(user.id, isbn13, req.rating, req.review_text)
    except BookNotFound:
        return JSONResponse(status_code=404, content={"error": "book_not_found"})
    except AlreadyReviewed:
        return JSONResponse(status_code=409, content={"error": "already_reviewed"})
