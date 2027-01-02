"""성인 독서 기록(/api/v1/reading-records)과 직접 입력 도서(/api/v1/manual-books).

로그인이 필요하다(CurrentUser). 성인 경로라 App Check는 요구하지 않는다
(docs/design.md '앱 구분'). 회원 id와 기록 내용은 로그에 남기지 않는다.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.deprecation import DeprecatedRoute
from app.core.errors import (
    ErrorResponse,
    InvalidField,
    InvalidInputError,
    RateLimitedError,
)
from app.core.ratelimit import user_rate_limit

from . import export, service
from .cursor import InvalidCursor
from .errors import BookInUse, BookNotFound, DuplicateRecord, ManualBookNotFound, RecordNotFound
from .schemas import (
    CalendarQuery,
    CreateManualBookRequest,
    CreateRecordRequest,
    ListRecordsQuery,
    ManualBookListResponse,
    ManualBookResponse,
    ReadingCalendarResponse,
    RecordItem,
    RecordListResponse,
    UpdateManualBookRequest,
    UpdateRecordRequest,
)

v1_router = APIRouter(prefix="/api/v1", tags=["reading-records"])
legacy_router = APIRouter(
    prefix="/api", tags=["reading-records"], route_class=DeprecatedRoute, include_in_schema=False
)

# 기록 등록은 새 ISBN이면 예스24를 부르므로 회원당 분당 30회로 막는다(옛 앱과 같다).
# 직접 입력 도서 등록도 같은 한도를 따로 센다. 메모리 기반이라 인스턴스 하나 기준이다(#54)
_RECORD_CREATE_LIMIT = Depends(user_rate_limit("reading_records_create", 30, 60))
_MANUAL_BOOK_CREATE_LIMIT = Depends(user_rate_limit("manual_books_create", 30, 60))
# 내보내기는 한 번에 예스24를 수백 번 부를 수 있다
_EXPORT_LIMIT = Depends(user_rate_limit("reading_records_export", 5, 60))

_AUTH: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "로그인 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중(account_deleted)"},
}
_INPUT: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
}
_LIMITED: dict[int | str, dict[str, Any]] = {
    429: {"model": RateLimitedError, "description": "요청 제한(회원당 분당 30회)"},
}
_UPSTREAM: dict[int | str, dict[str, Any]] = {
    503: {
        "model": ErrorResponse,
        "description": "예스24를 쓸 수 없음(책 정보를 채우지 못한 책은 null)",
    },
}
_RECORD_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "기록이 없거나 내 기록이 아님(not_found)"},
}
_MANUAL_BOOK_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {
        "model": ErrorResponse,
        "description": "직접 입력 도서가 없거나 내 도서가 아님. ISBN 도서도 같다(not_found)",
    },
}
_DUPLICATE: dict[int | str, dict[str, Any]] = {
    409: {
        "model": ErrorResponse,
        "description": "같은 책을 같은 날짜에 이미 기록함(duplicate_record)",
    },
}


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


@v1_router.get(
    "/reading-records",
    response_model=RecordListResponse,
    responses={**_AUTH, **_INPUT, **_UPSTREAM},
    summary="내 독서 기록 목록",
)
@legacy_router.get(
    "/reading-records",
    response_model=RecordListResponse,
    responses={**_AUTH, **_INPUT, **_UPSTREAM},
)
async def list_records(
    query: Annotated[ListRecordsQuery, Query()], user: CurrentUser
) -> RecordListResponse:
    """읽은 날짜 최신순. `nextCursor`를 `cursor`로 보내 다음 페이지를 받는다.

    `isbn13`(숫자 13자리)을 주면 그 책의 내 기록만 준다. 직접 입력 도서는 나오지 않는다.
    `year`·`month`·`category`와 함께 쓰면 모두 만족하는 기록만 준다."""
    try:
        page = await service.list_records(user.id, query)
    except InvalidCursor:
        raise InvalidField("cursor") from None
    return RecordListResponse(
        items=await service.to_items(page.items), next_cursor=page.next_cursor
    )


@v1_router.post(
    "/reading-records",
    status_code=201,
    response_model=RecordItem,
    dependencies=[_RECORD_CREATE_LIMIT],
    responses={
        **_AUTH,
        **_INPUT,
        **_LIMITED,
        **_DUPLICATE,
        **_UPSTREAM,
        404: {"model": ErrorResponse, "description": "예스24에 없는 ISBN(book_not_found)"},
    },
    summary="독서 기록 등록",
)
@legacy_router.post(
    "/reading-records",
    status_code=201,
    response_model=RecordItem,
    dependencies=[_RECORD_CREATE_LIMIT],
    responses={
        **_AUTH,
        **_INPUT,
        **_LIMITED,
        **_DUPLICATE,
        **_UPSTREAM,
        404: {"model": ErrorResponse, "description": "예스24에 없는 ISBN(book_not_found)"},
    },
)
async def create_record(req: CreateRecordRequest, user: CurrentUser) -> RecordItem | JSONResponse:
    """책은 `isbn13`(검색해서 고른 책) 또는 `bookId`(직접 입력한 책) 중 하나로 지정한다."""
    try:
        row = await service.create_record(user.id, req)
    except BookNotFound:
        return _error(404, "book_not_found")
    except DuplicateRecord:
        return _error(409, "duplicate_record")
    return await service.to_item(row)


# calendar와 export는 /{record_id}보다 먼저 등록해야 기록 id로 해석되지 않는다
@v1_router.get(
    "/reading-records/calendar",
    response_model=ReadingCalendarResponse,
    responses={**_AUTH, **_INPUT},
    summary="내 독서 캘린더",
)
async def get_calendar(
    query: Annotated[CalendarQuery, Query()], user: CurrentUser
) -> ReadingCalendarResponse:
    """한 달 동안 읽은 책을 날짜별로 준다. 예스24가 멈춰도 200이고, 그 책의 `title`과 `coverUrl`만
    null이다."""
    return await service.calendar(user.id, query)


@v1_router.get(
    "/reading-records/export",
    response_class=Response,
    dependencies=[_EXPORT_LIMIT],
    responses={
        **_AUTH,
        429: {"model": RateLimitedError, "description": "요청 제한(회원당 분당 5회)"},
        200: {
            "content": {"text/csv": {"schema": {"type": "string"}}},
            "description": "CSV 파일(UTF-8, BOM 포함)",
        },
    },
    summary="내 독서 기록 CSV 내보내기",
)
async def export_records(user: CurrentUser) -> Response:
    """내 기록 전부를 최신순으로 담은 CSV 파일. 컬럼은 읽은날짜, 제목, 저자, 출판사, ISBN13,
    카테고리, 평점, 후기다. 기록이 없으면 제목 줄만 있다.

    예스24에서 가져오지 못한 책은 제목, 저자, 출판사를 비운다. 처음 조회하는 책이 많으면 1분
    가까이 걸릴 수 있으니 앱의 요청 제한 시간을 늘려 부른다. 시간이 모자라 비운 책은 다시 부르면
    채워진다."""
    return Response(
        content=await service.export_csv(user.id),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{export.FILENAME}"',
            "Cache-Control": "private, no-store",
        },
    )


@v1_router.get(
    "/reading-records/{record_id}",
    response_model=RecordItem,
    responses={**_AUTH, **_INPUT, **_RECORD_NOT_FOUND, **_UPSTREAM},
    summary="독서 기록 하나",
)
@legacy_router.get(
    "/reading-records/{record_id}",
    response_model=RecordItem,
    responses={**_AUTH, **_INPUT, **_RECORD_NOT_FOUND, **_UPSTREAM},
)
async def get_record(record_id: UUID, user: CurrentUser) -> RecordItem | JSONResponse:
    """남의 기록과 없는 기록은 모두 404."""
    try:
        row = await service.get_record(user.id, record_id)
    except RecordNotFound:
        return _error(404, "not_found")
    return await service.to_item(row)


@v1_router.patch(
    "/reading-records/{record_id}",
    response_model=RecordItem,
    responses={**_AUTH, **_INPUT, **_RECORD_NOT_FOUND, **_DUPLICATE, **_UPSTREAM},
    summary="독서 기록 수정",
)
@legacy_router.patch(
    "/reading-records/{record_id}",
    response_model=RecordItem,
    responses={**_AUTH, **_INPUT, **_RECORD_NOT_FOUND, **_DUPLICATE, **_UPSTREAM},
)
async def update_record(
    record_id: UUID, req: UpdateRecordRequest, user: CurrentUser
) -> RecordItem | JSONResponse:
    """보낸 필드만 바꾼다. 후기·카테고리 직접 지정은 null로 지울 수 있다."""
    try:
        row = await service.update_record(user.id, record_id, req)
    except RecordNotFound:
        return _error(404, "not_found")
    except DuplicateRecord:
        return _error(409, "duplicate_record")
    return await service.to_item(row)


@v1_router.delete(
    "/reading-records/{record_id}",
    status_code=204,
    response_class=Response,
    responses={**_AUTH, **_INPUT, **_RECORD_NOT_FOUND},
    summary="독서 기록 삭제",
)
@legacy_router.delete(
    "/reading-records/{record_id}",
    status_code=204,
    response_class=Response,
    responses={**_AUTH, **_INPUT, **_RECORD_NOT_FOUND},
)
async def delete_record(record_id: UUID, user: CurrentUser) -> Response:
    """되돌릴 수 없다. 직접 입력 도서는 지워지지 않는다."""
    try:
        await service.delete_record(user.id, record_id)
    except RecordNotFound:
        return _error(404, "not_found")
    return Response(status_code=204)


@v1_router.post(
    "/manual-books",
    status_code=201,
    response_model=ManualBookResponse,
    dependencies=[_MANUAL_BOOK_CREATE_LIMIT],
    responses={**_AUTH, **_INPUT, **_LIMITED},
    summary="직접 입력 도서 등록",
)
@legacy_router.post(
    "/manual-books",
    status_code=201,
    response_model=ManualBookResponse,
    dependencies=[_MANUAL_BOOK_CREATE_LIMIT],
    responses={**_AUTH, **_INPUT, **_LIMITED},
)
async def create_manual_book(req: CreateManualBookRequest, user: CurrentUser) -> ManualBookResponse:
    """검색에 없는 책을 직접 만든다. 만든 회원만 볼 수 있고, 응답의 `id`를 기록 등록의
    `bookId`로 쓴다."""
    return service.manual_book_response(await service.create_manual_book(user.id, req))


@v1_router.get(
    "/manual-books",
    response_model=ManualBookListResponse,
    responses=_AUTH,
    summary="내 직접 입력 도서 목록",
)
@legacy_router.get(
    "/manual-books",
    response_model=ManualBookListResponse,
    responses=_AUTH,
)
async def list_manual_books(user: CurrentUser) -> ManualBookListResponse:
    """내가 만든 직접 입력 도서를 최신순으로(최대 100권, 페이지 없음)."""
    rows = await service.list_manual_books(user.id)
    return ManualBookListResponse(items=[service.manual_book_response(r) for r in rows])


@v1_router.patch(
    "/manual-books/{book_id}",
    response_model=ManualBookResponse,
    responses={**_AUTH, **_INPUT, **_MANUAL_BOOK_NOT_FOUND},
    summary="직접 입력 도서 수정",
)
@legacy_router.patch(
    "/manual-books/{book_id}",
    response_model=ManualBookResponse,
    responses={**_AUTH, **_INPUT, **_MANUAL_BOOK_NOT_FOUND},
)
async def update_manual_book(
    book_id: UUID, req: UpdateManualBookRequest, user: CurrentUser
) -> ManualBookResponse | JSONResponse:
    """보낸 필드(`title`·`authors`·`category`)만 바꾼다. 저자는 null이나 빈 목록으로 지운다.
    이미 기록에 쓰인 도서도 고칠 수 있고 기록 목록에 바로 반영된다."""
    try:
        row = await service.update_manual_book(user.id, book_id, req)
    except ManualBookNotFound:
        return _error(404, "not_found")
    return service.manual_book_response(row)


@v1_router.delete(
    "/manual-books/{book_id}",
    status_code=204,
    response_class=Response,
    responses={
        **_AUTH,
        **_INPUT,
        **_MANUAL_BOOK_NOT_FOUND,
        409: {
            "model": ErrorResponse,
            "description": "기록이나 찜이 쓰고 있어 지울 수 없음(book_in_use). 그 기록부터 지운다",
        },
    },
    summary="직접 입력 도서 삭제",
)
@legacy_router.delete(
    "/manual-books/{book_id}",
    status_code=204,
    response_class=Response,
    responses={
        **_AUTH,
        **_INPUT,
        **_MANUAL_BOOK_NOT_FOUND,
        409: {
            "model": ErrorResponse,
            "description": "기록이나 찜이 쓰고 있어 지울 수 없음(book_in_use). 그 기록부터 지운다",
        },
    },
)
async def delete_manual_book(book_id: UUID, user: CurrentUser) -> Response:
    """기록이나 찜에 쓰인 도서는 지울 수 없다(409 `book_in_use`). 남의 도서, ISBN 도서, 없는 id는
    모두 404다."""
    try:
        await service.delete_manual_book(user.id, book_id)
    except ManualBookNotFound:
        return _error(404, "not_found")
    except BookInUse:
        return _error(409, "book_in_use")
    return Response(status_code=204)
