"""키즈 커뮤니티: 글·댓글·좋아요·조회수·신고·차단·이미지(#50 7번).

- 글·댓글 쓰기는 커뮤니티 이용 규약(`kids_community`) 동의가 있어야 한다(옛 앱은 기기 저장소와
  `profiles.eula_agreed_at`으로 확인). 동의는 `POST /api/v1/me/consents`로 저장한다
- 조회수는 글 상세를 연 회원 수(회원당 한 번), 좋아요도 회원당 한 번이다
- 차단은 서버에 저장해 기기를 바꿔도 유지한다. 옛 앱처럼 차단하면 그 글·댓글을 자동으로 신고한다
- 이미지는 공개 접근을 막은 버킷에 두고, 글을 볼 수 있는 회원에게만 이 서버가 전달한다
"""

from uuid import UUID, uuid4

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.gcs import storage
from app.modules.kids import store
from app.modules.kids.cursor import decode_cursor, encode_cursor
from app.modules.kids.kst import as_utc
from app.modules.kids.models import Report

from . import images, repository
from .repository import CommentRow, PostRow
from .schemas import (
    PREVIEW_LENGTH,
    BlockItem,
    BlockListResponse,
    CommentItem,
    CommentListResponse,
    CreateBlockRequest,
    CreateCommentRequest,
    CreatePostRequest,
    CreateReportRequest,
    LikeResponse,
    ListCommentsQuery,
    ListPostsQuery,
    ListReportsQuery,
    PostDetail,
    PostListResponse,
    PostSummary,
    ReportItem,
    ReportListResponse,
)

IMAGE_PREFIX = "posts/"
AUTO_REPORT_TITLE = "사용자 차단으로 인한 자동 신고"
REPORT_TITLES = {"post": "게시글 신고", "comment": "댓글 신고"}


class NotFound(Exception):
    """없거나 볼 수 없는 글·댓글(지웠거나 차단한 회원의 것). 404 not_found."""


class ConsentRequired(Exception):
    """커뮤니티 이용 규약 동의가 없다. 403 community_terms_required."""


class InvalidParent(Exception):
    """답글을 달 수 없는 댓글. 400 invalid_input(parentId)."""


class CannotBlockSelf(Exception):
    """내 글·댓글로 나를 차단하려 했다. 400 cannot_block_self."""


def _bucket() -> str:
    if not settings.kids_community_bucket:
        raise UpstreamUnavailable("gcs", "bucket not configured")
    return settings.kids_community_bucket


def _image_path(post_id: int) -> str:
    return f"/api/v1/kids/posts/{post_id}/image"


def _summary_fields(row: PostRow, user_id: UUID) -> dict:
    return {
        "id": row.id,
        "category": row.category,
        "title": row.title,
        "preview": row.content[:PREVIEW_LENGTH],
        "author_nickname": row.author_nickname,
        "is_notice": bool(row.is_notice),
        "is_mine": row.user_id == user_id,
        "has_image": row.image_url is not None,
        "view_count": row.view_count,
        "like_count": row.like_count,
        "comment_count": row.comment_count,
        "created_at": as_utc(row.created_at),
    }


async def list_posts(user_id: UUID, query: ListPostsQuery) -> PostListResponse:
    async with store.transaction(user_id) as session:
        rows, has_next = await repository.list_posts(
            session,
            user_id,
            category=query.category,
            sort=query.sort,
            q=query.q,
            page=query.page,
        )
    return PostListResponse(
        items=[PostSummary(**_summary_fields(r, user_id)) for r in rows],
        page=query.page,
        has_next=has_next,
    )


async def _detail(session, user_id: UUID, post_id: int) -> PostDetail:
    row = await repository.get_post(session, user_id, post_id)
    if row is None:
        raise NotFound
    return PostDetail(
        **_summary_fields(row, user_id),
        content=row.content,
        image_url=_image_path(row.id) if row.image_url else None,
        liked_by_me=await repository.liked(session, user_id, post_id),
    )


async def get_post(user_id: UUID, post_id: int) -> PostDetail:
    """상세를 열면 조회로 센다(회원당 한 번)."""
    async with store.transaction(user_id) as session:
        if await repository.post_author(session, user_id, post_id) is None:
            raise NotFound
        await repository.record_view(session, user_id, post_id)
        return await _detail(session, user_id, post_id)


async def create_post(user_id: UUID, req: CreatePostRequest) -> PostDetail:
    image_url = f"gs://{_bucket()}/{IMAGE_PREFIX}{req.image_key}" if req.image_key else None
    async with store.transaction(user_id) as session:
        if not await repository.has_community_consent(session, user_id):
            raise ConsentRequired
        post_id = await repository.add_post(
            session,
            user_id,
            category=req.category,
            title=req.title,
            content=req.content,
            image_url=image_url,
        )
        return await _detail(session, user_id, post_id)


async def delete_post(user_id: UUID, post_id: int) -> None:
    """내 글만 지운다(지우기 표시).

    이미지는 관리자 확인을 위해 버킷에 남지만 더는 전달하지 않는다.
    """
    async with store.transaction(user_id) as session:
        if not await repository.soft_delete_post(session, user_id, post_id):
            raise NotFound


async def set_like(user_id: UUID, post_id: int, *, on: bool) -> LikeResponse:
    async with store.transaction(user_id) as session:
        if await repository.post_author(session, user_id, post_id) is None:
            raise NotFound
        if on:
            await repository.like(session, user_id, post_id)
        else:
            await repository.unlike(session, user_id, post_id)
        return LikeResponse(liked=on, like_count=await repository.like_count(session, post_id))


def _comment(row: CommentRow, user_id: UUID) -> CommentItem:
    deleted = bool(row.is_deleted)
    return CommentItem(
        id=row.id,
        parent_id=row.parent_id,
        is_deleted=deleted,
        content=None if deleted else row.content,
        author_nickname=None if deleted else row.author_nickname,
        is_mine=row.author_id == user_id,
        created_at=as_utc(row.created_at),
    )


async def list_comments(
    user_id: UUID, post_id: int, query: ListCommentsQuery
) -> CommentListResponse:
    async with store.transaction(user_id) as session:
        if await repository.post_author(session, user_id, post_id) is None:
            raise NotFound
        rows, has_more = await repository.list_comments(
            session, user_id, post_id, limit=query.limit, after=query.cursor
        )
    return CommentListResponse(
        items=[_comment(r, user_id) for r in rows],
        next_cursor=rows[-1].id if has_more and rows else None,
    )


async def create_comment(user_id: UUID, post_id: int, req: CreateCommentRequest) -> CommentItem:
    async with store.transaction(user_id) as session:
        if await repository.post_author(session, user_id, post_id) is None:
            raise NotFound
        if not await repository.has_community_consent(session, user_id):
            raise ConsentRequired
        if req.parent_id is not None and not await repository.comment_parent_ok(
            session, post_id, req.parent_id
        ):
            raise InvalidParent
        row = await repository.add_comment(session, user_id, post_id, req.content, req.parent_id)
    return _comment(row, user_id)


async def delete_comment(user_id: UUID, comment_id: int) -> None:
    async with store.transaction(user_id) as session:
        if not await repository.soft_delete_comment(session, user_id, comment_id):
            raise NotFound


def _report(row: Report) -> ReportItem:
    return ReportItem(
        id=str(row.id),
        type=row.type,
        title=row.title,
        content=row.content,
        target_type=row.target_type,
        status=row.status,
        reply_content=row.reply_content,
        created_at=as_utc(row.created_at),
    )


async def create_report(user_id: UUID, req: CreateReportRequest) -> ReportItem:
    """신고 대상은 지금 볼 수 있는 글·댓글이어야 한다(아니면 NotFound)."""
    async with store.transaction(user_id) as session:
        if req.type == "report":
            if req.target_type == "post":
                found = await repository.post_author(session, user_id, req.target_id or 0)
            else:
                found = await repository.comment_target(session, user_id, req.target_id or 0)
            if found is None:
                raise NotFound
            title = REPORT_TITLES[req.target_type or "post"]
        else:
            title = req.title or ""
        row = await repository.add_report(
            session,
            user_id,
            type_=req.type,
            title=title,
            content=req.content,
            target_type=req.target_type,
            target_id=str(req.target_id) if req.target_id is not None else None,
        )
        return _report(row)


async def list_reports(user_id: UUID, query: ListReportsQuery) -> ReportListResponse:
    """잘못된 커서는 InvalidCursor."""
    after = decode_cursor(query.cursor) if query.cursor is not None else None
    async with store.transaction(user_id) as session:
        rows, has_more = await repository.list_reports(
            session, user_id, limit=query.limit, after=after
        )
        items = [_report(r) for r in rows]
    last = rows[-1] if rows else None
    return ReportListResponse(
        items=items,
        next_cursor=encode_cursor(as_utc(last.created_at), last.id) if has_more and last else None,
    )


async def create_block(user_id: UUID, req: CreateBlockRequest) -> None:
    """글·댓글의 작성자를 차단하고 그 글·댓글을 자동 신고한다(옛 앱과 같다)."""
    async with store.transaction(user_id) as session:
        if req.post_id is not None:
            author = await repository.post_author(
                session, user_id, req.post_id, include_blocked=True
            )
            target_type, target_id = "post", req.post_id
        else:
            found = await repository.comment_target(
                session, user_id, req.comment_id or 0, include_blocked=True
            )
            author = found[1] if found else None
            target_type, target_id = "comment", req.comment_id or 0
        if author is None:
            raise NotFound
        if author == user_id:
            raise CannotBlockSelf
        await repository.block(session, user_id, author)
        await repository.add_report(
            session,
            user_id,
            type_="report",
            title=AUTO_REPORT_TITLE,
            content="작성자 차단에 따른 자동 신고",
            target_type=target_type,
            target_id=str(target_id),
        )


async def list_blocks(user_id: UUID) -> BlockListResponse:
    async with store.transaction(user_id) as session:
        rows = await repository.list_blocks(session, user_id)
    return BlockListResponse(
        items=[
            BlockItem(id=r.id, nickname=r.nickname, created_at=as_utc(r.created_at)) for r in rows
        ]
    )


async def delete_block(user_id: UUID, block_id: int) -> None:
    async with store.transaction(user_id) as session:
        if not await repository.unblock(session, user_id, block_id):
            raise NotFound


async def upload_image(data: bytes) -> str:
    """메타데이터를 지워 버킷에 올리고 글쓰기에 쓸 키를 돌려준다.

    받을 수 없는 파일은 InvalidImage.
    """
    bucket = _bucket()
    cleaned, content_type = images.strip_metadata(data)
    key = f"{uuid4().hex}.{images.EXTENSIONS[content_type]}"
    await storage.upload(bucket, IMAGE_PREFIX + key, cleaned, content_type)
    return key


async def post_image(user_id: UUID, post_id: int) -> tuple[bytes, str]:
    """글을 볼 수 있을 때만 이미지를 준다. 없으면 NotFound."""
    async with store.transaction(user_id) as session:
        image_url = await repository.post_image(session, user_id, post_id)
    bucket = _bucket()
    prefix = f"gs://{bucket}/"
    if not image_url or not image_url.startswith(prefix):
        raise NotFound
    found = await storage.download(bucket, image_url.removeprefix(prefix))
    if found is None:
        raise NotFound
    return found
