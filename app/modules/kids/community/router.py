"""키즈 커뮤니티 API(/api/v1/kids/posts·comments·reports·blocks·community/images, #50 7번).

Cloud SQL 전환(`KIDS_CLOUDSQL_ENABLED`) 전에는 503. 글·댓글 본문, 신고 사유, 이미지 내용은 로그에
남기지 않는다.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from app.core.auth import CurrentUser
from app.core.errors import ErrorResponse, InvalidField, InvalidInputError, RateLimitedError
from app.core.ratelimit import user_rate_limit
from app.modules.kids import store
from app.modules.kids.cursor import InvalidCursor

from . import images, service
from .schemas import (
    BlockListResponse,
    CommentItem,
    CommentListResponse,
    CreateBlockRequest,
    CreateCommentRequest,
    CreatePostRequest,
    CreateReportRequest,
    ImageUploadResponse,
    LikeResponse,
    ListCommentsQuery,
    ListPostsQuery,
    ListReportsQuery,
    PostDetail,
    PostListResponse,
    ReportItem,
    ReportListResponse,
)
from .service import CannotBlockSelf, ConsentRequired, InvalidParent, NotFound

router = APIRouter(tags=["kids"], dependencies=[Depends(store.require_cloudsql)])

# 회원당 호출 제한(메모리 기준, #54). 도배와 이미지 저장 비용을 막는다
_POST_LIMIT = Depends(user_rate_limit("kids_posts_create", 10, 600))
_COMMENT_LIMIT = Depends(user_rate_limit("kids_comments_create", 30, 600))
_LIKE_LIMIT = Depends(user_rate_limit("kids_post_likes", 60, 60))
_REPORT_LIMIT = Depends(user_rate_limit("kids_reports_create", 20, 3600))
_BLOCK_LIMIT = Depends(user_rate_limit("kids_blocks_create", 20, 3600))
_IMAGE_UPLOAD_LIMIT = Depends(user_rate_limit("kids_community_images", 10, 600))
_IMAGE_VIEW_LIMIT = Depends(user_rate_limit("kids_post_images", 300, 60))

_COMMON: dict[int | str, dict[str, Any]] = {
    400: {"model": InvalidInputError, "description": "입력 검증 실패"},
    401: {"model": ErrorResponse, "description": "로그인 또는 App Check 토큰이 없거나 잘못됨"},
    403: {"model": ErrorResponse, "description": "탈퇴 유예 중이거나 허용되지 않은 앱"},
    503: {"model": ErrorResponse, "description": "키즈 데이터 저장소나 이미지 저장소를 쓸 수 없음"},
}
_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "없거나 볼 수 없는 글·댓글(not_found)"}
}
_CONSENT: dict[int | str, dict[str, Any]] = {
    403: {
        "model": ErrorResponse,
        "description": "커뮤니티 이용 규약(kids_community) 동의 필요(community_terms_required), "
        "탈퇴 유예 중이거나 허용되지 않은 앱",
    }
}


def _limited(description: str) -> dict[int | str, dict[str, Any]]:
    return {429: {"model": RateLimitedError, "description": description}}


PostId = Annotated[int, Path(ge=1, description="글 id")]
CommentId = Annotated[int, Path(ge=1, description="댓글 id")]

_NOT_FOUND_BODY = {"error": "not_found"}
_CONSENT_BODY = {"error": "community_terms_required"}


@router.get(
    "/posts", response_model=PostListResponse, responses=_COMMON, summary="커뮤니티 글 목록"
)
async def list_posts(
    query: Annotated[ListPostsQuery, Query()], user: CurrentUser
) -> PostListResponse:
    """공지가 먼저, 그다음 최신순 또는 조회수순. 지운 글과 내가 차단한 회원의 글은 빠진다."""
    return await service.list_posts(user.id, query)


@router.post(
    "/posts",
    status_code=201,
    response_model=PostDetail,
    dependencies=[_POST_LIMIT],
    responses={**_COMMON, **_CONSENT, **_limited("요청 제한(회원당 10분 10회)")},
    summary="커뮤니티 글쓰기",
)
async def create_post(req: CreatePostRequest, user: CurrentUser) -> PostDetail | JSONResponse:
    """이미지는 먼저 `POST /community/images`로 올리고 받은 `imageKey`를 보낸다."""
    try:
        return await service.create_post(user.id, req)
    except ConsentRequired:
        return JSONResponse(status_code=403, content=_CONSENT_BODY)


@router.get(
    "/posts/{post_id}",
    response_model=PostDetail,
    responses={**_COMMON, **_NOT_FOUND},
    summary="커뮤니티 글 상세",
)
async def get_post(post_id: PostId, user: CurrentUser) -> PostDetail | JSONResponse:
    """열면 조회로 센다(회원당 한 번)."""
    try:
        return await service.get_post(user.id, post_id)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)


@router.delete(
    "/posts/{post_id}",
    status_code=204,
    responses={**_COMMON, **_NOT_FOUND},
    summary="내 글 지우기",
)
async def delete_post(post_id: PostId, user: CurrentUser) -> Response:
    """내 글만 지울 수 있다. 남의 글과 없는 글은 모두 404."""
    try:
        await service.delete_post(user.id, post_id)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)
    return Response(status_code=204)


@router.get(
    "/posts/{post_id}/image",
    response_class=Response,
    dependencies=[_IMAGE_VIEW_LIMIT],
    responses={
        **_COMMON,
        **_NOT_FOUND,
        **_limited("요청 제한(회원당 분당 300회)"),
        200: {"content": {"image/jpeg": {}, "image/png": {}}, "description": "이미지"},
    },
    summary="커뮤니티 글 이미지",
)
async def get_post_image(post_id: PostId, user: CurrentUser) -> Response:
    """글을 볼 수 있는 회원에게만 준다. 앱은 로그인·App Check 헤더를 붙여 받는다."""
    try:
        content, content_type = await service.post_image(user.id, post_id)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)
    return Response(
        content=content,
        media_type=content_type,
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.put(
    "/posts/{post_id}/like",
    response_model=LikeResponse,
    dependencies=[_LIKE_LIMIT],
    responses={**_COMMON, **_NOT_FOUND, **_limited("요청 제한(회원당 분당 60회, 취소 포함)")},
    summary="좋아요",
)
async def like_post(post_id: PostId, user: CurrentUser) -> LikeResponse | JSONResponse:
    """회원당 한 번. 이미 눌렀어도 성공이다."""
    try:
        return await service.set_like(user.id, post_id, on=True)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)


@router.delete(
    "/posts/{post_id}/like",
    response_model=LikeResponse,
    dependencies=[_LIKE_LIMIT],
    responses={**_COMMON, **_NOT_FOUND, **_limited("요청 제한(회원당 분당 60회, 누르기 포함)")},
    summary="좋아요 취소",
)
async def unlike_post(post_id: PostId, user: CurrentUser) -> LikeResponse | JSONResponse:
    """좋아요를 누르지 않았어도 성공이다."""
    try:
        return await service.set_like(user.id, post_id, on=False)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)


@router.get(
    "/posts/{post_id}/comments",
    response_model=CommentListResponse,
    responses={**_COMMON, **_NOT_FOUND},
    summary="댓글 목록",
)
async def list_comments(
    post_id: PostId, query: Annotated[ListCommentsQuery, Query()], user: CurrentUser
) -> CommentListResponse | JSONResponse:
    """오래된 순. 답글은 `parentId`로 원댓글에 붙인다."""
    try:
        return await service.list_comments(user.id, post_id, query)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)


@router.post(
    "/posts/{post_id}/comments",
    status_code=201,
    response_model=CommentItem,
    dependencies=[_COMMENT_LIMIT],
    responses={
        **_COMMON,
        **_CONSENT,
        **_NOT_FOUND,
        **_limited("요청 제한(회원당 10분 30회)"),
    },
    summary="댓글·답글 쓰기",
)
async def create_comment(
    post_id: PostId, req: CreateCommentRequest, user: CurrentUser
) -> CommentItem | JSONResponse:
    """답글은 같은 글의 원댓글에만 단다. 답글에 답글을 달면 400(field `parentId`)."""
    try:
        return await service.create_comment(user.id, post_id, req)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)
    except ConsentRequired:
        return JSONResponse(status_code=403, content=_CONSENT_BODY)
    except InvalidParent:
        raise InvalidField("parentId") from None


@router.delete(
    "/comments/{comment_id}",
    status_code=204,
    responses={**_COMMON, **_NOT_FOUND},
    summary="내 댓글 지우기",
)
async def delete_comment(comment_id: CommentId, user: CurrentUser) -> Response:
    """내 댓글만 지울 수 있다. 답글이 남아 있는 원댓글은 목록에 `isDeleted` 자리로 남는다."""
    try:
        await service.delete_comment(user.id, comment_id)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)
    return Response(status_code=204)


@router.post(
    "/reports",
    status_code=201,
    response_model=ReportItem,
    dependencies=[_REPORT_LIMIT],
    responses={**_COMMON, **_NOT_FOUND, **_limited("요청 제한(회원당 시간당 20회)")},
    summary="신고·문의",
)
async def create_report(req: CreateReportRequest, user: CurrentUser) -> ReportItem | JSONResponse:
    """관리자가 처리하면 `status`와 `replyContent`가 바뀐다. 신고 대상이 없으면 404."""
    try:
        return await service.create_report(user.id, req)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)


@router.get(
    "/reports",
    response_model=ReportListResponse,
    responses=_COMMON,
    summary="내 신고·문의 목록",
)
async def list_reports(
    query: Annotated[ListReportsQuery, Query()], user: CurrentUser
) -> ReportListResponse:
    """최신순."""
    try:
        return await service.list_reports(user.id, query)
    except InvalidCursor:
        raise InvalidField("cursor") from None


@router.post(
    "/blocks",
    status_code=204,
    dependencies=[_BLOCK_LIMIT],
    responses={
        **_COMMON,
        **_NOT_FOUND,
        **_limited("요청 제한(회원당 시간당 20회)"),
        400: {
            "model": ErrorResponse,
            "description": "입력 검증 실패(invalid_input) 또는 내 글·댓글(cannot_block_self)",
        },
    },
    summary="작성자 차단",
)
async def create_block(req: CreateBlockRequest, user: CurrentUser) -> Response:
    """글·댓글의 작성자를 차단하고 그 글·댓글을 자동 신고한다. 이미 차단했어도 성공이다.

    내 글·댓글이면 400 `cannot_block_self`.
    """
    try:
        await service.create_block(user.id, req)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)
    except CannotBlockSelf:
        return JSONResponse(status_code=400, content={"error": "cannot_block_self"})
    return Response(status_code=204)


@router.get(
    "/blocks", response_model=BlockListResponse, responses=_COMMON, summary="차단한 회원 목록"
)
async def list_blocks(user: CurrentUser) -> BlockListResponse:
    """차단 id와 지금 닉네임만 준다(회원 id 없음)."""
    return await service.list_blocks(user.id)


@router.delete(
    "/blocks/{block_id}",
    status_code=204,
    responses={**_COMMON, **_NOT_FOUND},
    summary="차단 해제",
)
async def delete_block(
    block_id: Annotated[int, Path(ge=1, description="차단 id")], user: CurrentUser
) -> Response:
    """목록에서 받은 차단 id로 해제한다. 자동으로 넣은 신고는 취소되지 않는다."""
    try:
        await service.delete_block(user.id, block_id)
    except NotFound:
        return JSONResponse(status_code=404, content=_NOT_FOUND_BODY)
    return Response(status_code=204)


@router.post(
    "/community/images",
    status_code=201,
    response_model=ImageUploadResponse,
    dependencies=[_IMAGE_UPLOAD_LIMIT],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
                "image/png": {"schema": {"type": "string", "format": "binary"}},
            },
        }
    },
    responses={
        **_COMMON,
        **_limited("요청 제한(회원당 10분 10회)"),
        400: {"model": ErrorResponse, "description": "JPEG·PNG가 아니거나 깨짐(invalid_image)"},
        413: {"model": ErrorResponse, "description": "5MB 초과(image_too_large)"},
    },
    summary="커뮤니티 이미지 올리기",
)
async def upload_image(request: Request, user: CurrentUser) -> ImageUploadResponse | JSONResponse:
    """요청 본문에 이미지 파일 그대로(멀티파트 아님). JPEG·PNG, 5MB까지.

    위치·기기 같은 메타데이터는 지우고 저장한다. 앱은 회전을 반영한 이미지를 보내는 것이 좋다.
    """
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > images.MAX_IMAGE_BYTES:
            return JSONResponse(status_code=413, content={"error": "image_too_large"})
    try:
        key = await service.upload_image(bytes(data))
    except images.InvalidImage:
        return JSONResponse(status_code=400, content={"error": "invalid_image"})
    return ImageUploadResponse(image_key=key)
