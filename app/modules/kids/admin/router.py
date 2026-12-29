"""키즈 관리자 API(/api/v1/kids/admin/*, #50). bookok-web `/admin`이 부른다.

관리자(`users.is_admin`)가 아니면 403 `admin_required`. Cloud SQL 전환(`KIDS_CLOUDSQL_ENABLED`)
전에는 503. 글·댓글 본문, 신고 사유, 회원 정보는 로그에 남기지 않는다.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import AdminRequired, ErrorResponse, InvalidInputError
from app.modules.kids import store

from . import service
from .schemas import (
    AdminComment,
    AdminCommentListResponse,
    AdminPopup,
    AdminPopupListResponse,
    AdminPost,
    AdminPostListResponse,
    AdminReport,
    AdminReportListResponse,
    AdminStatsResponse,
    AdminUser,
    AdminUserListResponse,
    CreateNoticeRequest,
    CreatePopupRequest,
    ListCommentsQuery,
    ListPostsQuery,
    ListReportsQuery,
    ListUsersQuery,
    LiteracyItemsQuery,
    LiteracyItemsResponse,
    StatsQuery,
    UpdateCommentRequest,
    UpdatePopupRequest,
    UpdatePostRequest,
    UpdateReportRequest,
    UpdateUserRequest,
)
from .service import CannotChangeSelf, NotFound


async def require_admin(user: CurrentUser) -> None:
    """관리자만 통과한다. 경로 함수의 `CurrentUser`와 같은 의존성이라 토큰은 한 번만 확인한다."""
    if not user.is_admin:
        raise AdminRequired


router = APIRouter(
    prefix="/admin",
    tags=["kids-admin"],
    dependencies=[Depends(require_admin), Depends(store.require_cloudsql)],
)

_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {
        "model": ErrorResponse,
        "description": "관리자가 아님(admin_required), 탈퇴 유예 중이거나 허용되지 않은 앱",
    },
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소나 이미지 저장소를 쓸 수 없음"},
}
_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "없음(not_found)"}
}
_NOT_FOUND_BODY = {"error": "not_found"}

PostId = Annotated[int, Path(ge=1, description="글 id")]
CommentId = Annotated[int, Path(ge=1, description="댓글 id")]


def _not_found() -> JSONResponse:
    return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)


@router.get("/stats", response_model=AdminStatsResponse, responses=_COMMON, summary="관리자 통계")
async def stats(query: Annotated[StatsQuery, Query()], user: CurrentUser) -> AdminStatsResponse:
    """우리 DB의 전체 건수와 기간 안에 생긴 건수. 방문·사용 시간은 없다."""
    return await service.stats(user.id, query.period)


@router.get(
    "/literacy-items",
    response_model=LiteracyItemsResponse,
    responses=_COMMON,
    summary="문해력 문항 분석",
)
async def literacy_items(
    query: Annotated[LiteracyItemsQuery, Query()], user: CurrentUser
) -> LiteracyItemsResponse:
    """검수된 문항마다 응답 수·정답률·모르겠어요 비율·변별도와 재검수 필요 여부를 준다."""
    return await service.literacy_items(user.id, query.grade_level)


@router.get("/users", response_model=AdminUserListResponse, responses=_COMMON, summary="회원 목록")
async def list_users(
    query: Annotated[ListUsersQuery, Query()], user: CurrentUser
) -> AdminUserListResponse:
    """가입 최신순. 성인 앱·웹 회원과 탈퇴 유예 중인 회원도 들어 있다."""
    return await service.list_users(user.id, query)


@router.patch(
    "/users/{user_id}",
    response_model=AdminUser,
    responses={
        **_COMMON,
        **_NOT_FOUND,
        400: {
            "model": ErrorResponse,
            "description": "입력 검증 실패(invalid_input), 내 관리자 권한 해제(cannot_change_self)",
        },
    },
    summary="관리자 지정·해제",
)
async def update_user(
    user_id: UUID, req: UpdateUserRequest, user: CurrentUser
) -> AdminUser | JSONResponse:
    """다른 회원만 해제할 수 있다. 내 권한을 해제하면 400 `cannot_change_self`."""
    try:
        return await service.update_user(user.id, user_id, req)
    except NotFound:
        return _not_found()
    except CannotChangeSelf:
        return JSONResponse(status_code=400, content={"error": "cannot_change_self"})


@router.get(
    "/reports", response_model=AdminReportListResponse, responses=_COMMON, summary="신고·문의 목록"
)
async def list_reports(
    query: Annotated[ListReportsQuery, Query()], user: CurrentUser
) -> AdminReportListResponse:
    """처리 대기 중인 것이 먼저 온다. 신고는 대상 글·댓글의 지금 상태를 함께 준다."""
    return await service.list_reports(user.id, query)


@router.patch(
    "/reports/{report_id}",
    response_model=AdminReport,
    responses={**_COMMON, **_NOT_FOUND},
    summary="신고·문의 처리·반려",
)
async def update_report(
    report_id: UUID, req: UpdateReportRequest, user: CurrentUser
) -> AdminReport | JSONResponse:
    """답변은 신고자의 내 신고 목록에 보인다. 대상 글·댓글 숨김은 글·댓글 API로 따로 한다."""
    try:
        return await service.update_report(user.id, report_id, req)
    except NotFound:
        return _not_found()


@router.get("/posts", response_model=AdminPostListResponse, responses=_COMMON, summary="글 목록")
async def list_posts(
    query: Annotated[ListPostsQuery, Query()], user: CurrentUser
) -> AdminPostListResponse:
    """최신순. 숨기거나 지운 글도 들어 있다."""
    return await service.list_posts(user.id, query)


@router.post(
    "/posts", status_code=201, response_model=AdminPost, responses=_COMMON, summary="공지 쓰기"
)
async def create_notice(req: CreateNoticeRequest, user: CurrentUser) -> AdminPost:
    """작성자는 '북콕 운영팀'으로 보이고 커뮤니티 목록 맨 위에 온다."""
    return await service.create_notice(user.id, req)


@router.get(
    "/posts/{post_id}",
    response_model=AdminPost,
    responses={**_COMMON, **_NOT_FOUND},
    summary="글 상세",
)
async def get_post(post_id: PostId, user: CurrentUser) -> AdminPost | JSONResponse:
    """숨긴 글도 준다. 조회수로 세지 않는다."""
    try:
        return await service.get_post(user.id, post_id)
    except NotFound:
        return _not_found()


@router.patch(
    "/posts/{post_id}",
    response_model=AdminPost,
    responses={**_COMMON, **_NOT_FOUND},
    summary="공지 지정·글 숨김·복구",
)
async def update_post(
    post_id: PostId, req: UpdatePostRequest, user: CurrentUser
) -> AdminPost | JSONResponse:
    """보낸 필드만 바꾼다. 숨김은 회원이 지운 것과 같은 표시라 복구하면 다시 보인다."""
    try:
        return await service.update_post(user.id, post_id, req)
    except NotFound:
        return _not_found()


@router.get(
    "/posts/{post_id}/image",
    response_class=Response,
    responses={
        **_COMMON,
        **_NOT_FOUND,
        200: {"content": {"image/jpeg": {}, "image/png": {}}, "description": "이미지"},
    },
    summary="글 이미지(관리자)",
)
async def get_post_image(post_id: PostId, user: CurrentUser) -> Response:
    """숨긴 글의 이미지도 준다(신고 확인용)."""
    try:
        content, content_type = await service.post_image(user.id, post_id)
    except NotFound:
        return _not_found()
    return Response(
        content=content, media_type=content_type, headers={"Cache-Control": "private, no-store"}
    )


@router.get(
    "/comments", response_model=AdminCommentListResponse, responses=_COMMON, summary="댓글 목록"
)
async def list_comments(
    query: Annotated[ListCommentsQuery, Query()], user: CurrentUser
) -> AdminCommentListResponse:
    """최신순. 숨기거나 지운 댓글도 들어 있다."""
    return await service.list_comments(user.id, query)


@router.patch(
    "/comments/{comment_id}",
    response_model=AdminComment,
    responses={**_COMMON, **_NOT_FOUND},
    summary="댓글 숨김·복구",
)
async def update_comment(
    comment_id: CommentId, req: UpdateCommentRequest, user: CurrentUser
) -> AdminComment | JSONResponse:
    """숨김은 회원이 지운 것과 같은 표시라 복구하면 다시 보인다."""
    try:
        return await service.update_comment(user.id, comment_id, req)
    except NotFound:
        return _not_found()


@router.get(
    "/popups", response_model=AdminPopupListResponse, responses=_COMMON, summary="팝업 목록"
)
async def list_popups(user: CurrentUser) -> AdminPopupListResponse:
    """최신순. 꺼졌거나 만료된 팝업도 들어 있다."""
    return await service.list_popups(user.id)


@router.post(
    "/popups",
    status_code=201,
    response_model=AdminPopup,
    responses=_COMMON,
    summary="팝업 만들기",
)
async def create_popup(req: CreatePopupRequest, user: CurrentUser) -> AdminPopup:
    """주소는 https만 받는다. 앱에는 사용 중이고 만료되지 않은 것 중 가장 최근 하나만 보인다."""
    return await service.create_popup(user.id, req)


@router.patch(
    "/popups/{popup_id}",
    response_model=AdminPopup,
    responses={**_COMMON, **_NOT_FOUND},
    summary="팝업 고치기·켜고 끄기",
)
async def update_popup(
    popup_id: UUID, req: UpdatePopupRequest, user: CurrentUser
) -> AdminPopup | JSONResponse:
    """보낸 필드만 바꾼다. 켜고 끄기는 `isActive`."""
    try:
        return await service.update_popup(user.id, popup_id, req)
    except NotFound:
        return _not_found()
