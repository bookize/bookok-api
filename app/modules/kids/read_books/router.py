"""자녀 독서 기록 API(/api/v1/kids/children/{child_id}/read-books).

Cloud SQL 전환(`KIDS_CLOUDSQL_ENABLED`) 전에는 503. 기록 수정·삭제는 키즈 앱에 화면이 없어 두지
않는다. 관찰 기록·감상은 로그에 남기지 않는다.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidField, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit
from app.modules.kids import store
from app.modules.kids.books import BookNotFound
from app.modules.kids.cursor import InvalidCursor

from . import service
from .repository import DuplicateRecord
from .schemas import (
    CreateReadBookRequest,
    ListReadBooksQuery,
    ReadBookItem,
    ReadBookListResponse,
    ReadBookSummary,
)

router = APIRouter(tags=["kids"], dependencies=[Depends(store.require_cloudsql)])

# 새 ISBN이면 예스24를 부르므로 성인 기록과 같이 회원당 분당 30회(메모리 기준, #54)
_CREATE_LIMIT = Depends(user_rate_limit("kids_read_books_create", 30, 60))

_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    404: {"model": ErrorResponse, "description": "자녀가 없거나 내 자녀가 아님(not_found)"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소나 예스24를 쓸 수 없음"},
}


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


@router.get(
    "/children/{child_id}/read-books",
    response_model=ReadBookListResponse,
    responses=_COMMON,
    summary="자녀 독서 기록 목록",
)
async def list_read_books(
    child_id: int, query: Annotated[ListReadBooksQuery, Query()], user: CurrentUser
) -> ReadBookListResponse | JSONResponse:
    """읽은 시각 최신순. `nextCursor`를 `cursor`로 보내 다음 페이지를 받는다.

    `isbn13`을 주면 그 책의 기록만(읽었는지 확인). 책 제목·표지는 예스24에서 채우고, 조회에 실패한
    책은 `book.title` 등이 null이다.
    """
    try:
        page = await service.list_page(user.id, child_id, query)
    except InvalidCursor:
        raise InvalidField("cursor") from None
    except service.ChildNotFound:
        return _error(404, "not_found")
    return ReadBookListResponse(
        items=await service.to_items(page.items), next_cursor=page.next_cursor
    )


@router.get(
    "/children/{child_id}/read-books/summary",
    response_model=ReadBookSummary,
    responses=_COMMON,
    summary="자녀 독서 기록 요약",
)
async def read_books_summary(child_id: int, user: CurrentUser) -> ReadBookSummary | JSONResponse:
    """총 권수, 이번 달·지난달 권수(한국 날짜), 카테고리별 권수, 최근 90일 기록 날짜."""
    try:
        return await service.summary(user.id, child_id)
    except service.ChildNotFound:
        return _error(404, "not_found")


@router.post(
    "/children/{child_id}/read-books",
    status_code=201,
    response_model=ReadBookItem,
    dependencies=[_CREATE_LIMIT],
    responses={
        **_COMMON,
        404: {
            "model": ErrorResponse,
            "description": "자녀가 없거나 내 자녀가 아님(not_found), 예스24에 없는 ISBN"
            "(book_not_found)",
        },
        409: {
            "model": ErrorResponse,
            "description": "이 자녀가 이 책을 이미 기록함(duplicate_record), 오늘 챌린지를 이미"
            " 기록함(challenge_already_done)",
        },
        429: {"model": RateLimitedError, "description": "요청 제한(회원당 분당 30회)"},
    },
    summary="자녀 독서 기록 등록",
)
async def create_read_book(
    child_id: int, req: CreateReadBookRequest, user: CurrentUser
) -> ReadBookItem | JSONResponse:
    """책 기록(`isbn13`)이나 오늘의 독서 챌린지(`challenge`, 자녀마다 하루 한 번) 중 하나."""
    try:
        row = await service.create(user.id, child_id, req)
    except service.ChildNotFound:
        return _error(404, "not_found")
    except BookNotFound:
        return _error(404, "book_not_found")
    except DuplicateRecord:
        return _error(409, "duplicate_record")
    except service.ChallengeAlreadyDone:
        return _error(409, "challenge_already_done")
    return (await service.to_items([row]))[0]
