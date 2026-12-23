"""커뮤니티 저장(`kids.posts`·`comments`·`post_likes`·`post_views`·`reports`·`user_blocks`, 0013).

글·댓글·좋아요·조회 건수는 모두에게 공개라 회원 조건 없이 읽는다. 쓰기는 본인 이름으로만이고,
앱 코드와 RLS가 함께 막는다. 신고·차단은 본인 것만 읽는다. 회원 id와 본문은 로그에 남기지 않는다.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    Uuid,
    and_,
    bindparam,
    delete,
    exists,
    func,
    insert,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.users import User
from app.modules.kids.models import Comment, Post, PostLike, PostView, Report, UserBlock

from .schemas import PAGE_SIZE, PREVIEW_LENGTH, Category, PostSort

DEFAULT_NICKNAME = "사용자"


@dataclass(frozen=True)
class PostRow:
    id: int
    user_id: UUID
    category: str
    title: str
    content: str
    author_nickname: str
    is_notice: bool
    image_url: str | None
    view_count: int
    like_count: int
    comment_count: int
    created_at: datetime


@dataclass(frozen=True)
class CommentRow:
    id: int
    author_id: UUID
    parent_id: int | None
    is_deleted: bool
    content: str
    author_nickname: str
    created_at: datetime


@dataclass(frozen=True)
class BlockRow:
    id: int
    nickname: str | None
    created_at: datetime


def _count(model: type[PostLike] | type[PostView]) -> ColumnElement[int]:
    return (
        select(func.count())
        .select_from(model)
        .where(model.post_id == Post.id)
        .correlate(Post)
        .scalar_subquery()
    )


def _comment_count() -> ColumnElement[int]:
    return (
        select(func.count())
        .select_from(Comment)
        .where(Comment.post_id == Post.id, Comment.is_deleted.is_not(True))
        .correlate(Post)
        .scalar_subquery()
    )


def _not_blocked(user_id: UUID, author: Any) -> ColumnElement[bool]:
    blocked = select(UserBlock.id).where(
        UserBlock.user_id == user_id, UserBlock.blocked_user_id == author
    )
    return ~exists(blocked)


def _visible_post(user_id: UUID) -> ColumnElement[bool]:
    return and_(Post.is_deleted.is_not(True), _not_blocked(user_id, Post.user_id))


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _post_columns(preview: bool):
    content = func.substr(Post.content, 1, PREVIEW_LENGTH) if preview else Post.content
    return (
        Post.id,
        Post.user_id,
        Post.category,
        Post.title,
        content.label("content"),
        Post.author_nickname,
        Post.is_notice.is_(True).label("is_notice"),
        Post.image_url,
        _count(PostView).label("view_count"),
        _count(PostLike).label("like_count"),
        _comment_count().label("comment_count"),
        Post.created_at,
    )


async def list_posts(
    session: AsyncSession,
    user_id: UUID,
    *,
    category: Category | None,
    sort: PostSort,
    q: str | None,
    page: int,
) -> tuple[list[PostRow], bool]:
    view_count = _count(PostView)
    stmt = select(*_post_columns(preview=True)).where(_visible_post(user_id))
    if category is not None:
        stmt = stmt.where(Post.category == category)
    if q is not None:
        pattern = f"%{_escape_like(q.lower())}%"
        stmt = stmt.where(
            or_(
                func.lower(Post.title).like(pattern, escape="\\"),
                func.lower(Post.content).like(pattern, escape="\\"),
            )
        )
    order: list[Any] = [Post.is_notice.is_(True).desc()]
    if sort == "popular":
        order.append(view_count.desc())
    order += [Post.created_at.desc(), Post.id.desc()]
    stmt = stmt.order_by(*order).offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)
    rows = [PostRow(**r._mapping) for r in await session.execute(stmt)]
    return rows[:PAGE_SIZE], len(rows) > PAGE_SIZE


async def get_post(session: AsyncSession, user_id: UUID, post_id: int) -> PostRow | None:
    """지웠거나 내가 차단한 회원의 글은 None."""
    stmt = select(*_post_columns(preview=False)).where(Post.id == post_id, _visible_post(user_id))
    row = (await session.execute(stmt)).first()
    return PostRow(**row._mapping) if row else None


async def post_image(session: AsyncSession, user_id: UUID, post_id: int) -> str | None:
    stmt = select(Post.image_url).where(Post.id == post_id, _visible_post(user_id))
    return (await session.execute(stmt)).scalar_one_or_none()


async def nickname(session: AsyncSession, user_id: UUID) -> str:
    value = (
        await session.execute(select(User.nickname).where(User.id == user_id))
    ).scalar_one_or_none()
    return value or DEFAULT_NICKNAME


async def has_community_consent(session: AsyncSession, user_id: UUID) -> bool:
    """커뮤니티 이용 규약에 동의했는가(`public.user_consents`, api_kids는 SELECT만·RLS 본인 행)."""
    # 계정 공통 모델(app/modules/common)은 import하지 않는다(모듈 간 import 금지)
    stmt = text(
        "SELECT 1 FROM user_consents WHERE user_id = :user_id"
        " AND consent_type = 'kids_community' AND withdrawn_at IS NULL LIMIT 1"
    ).bindparams(bindparam("user_id", type_=Uuid))
    return (await session.execute(stmt, {"user_id": user_id})).first() is not None


async def add_post(
    session: AsyncSession,
    user_id: UUID,
    *,
    category: str,
    title: str,
    content: str,
    image_url: str | None,
) -> int:
    post = Post(
        user_id=user_id,
        category=category,
        title=title,
        content=content,
        author_nickname=await nickname(session, user_id),
        image_url=image_url,
    )
    session.add(post)
    await session.flush()
    return post.id


async def soft_delete_post(session: AsyncSession, user_id: UUID, post_id: int) -> bool:
    """내 글이면 지우기 표시. 없거나 남의 글이거나 이미 지웠으면 False."""
    stmt = (
        update(Post)
        .where(Post.id == post_id, Post.user_id == user_id, Post.is_deleted.is_not(True))
        .values(is_deleted=True)
    )
    return cast(CursorResult, await session.execute(stmt)).rowcount > 0


async def _insert_once(session: AsyncSession, row: PostLike | PostView) -> None:
    """회원당 한 행. 이미 있으면(동시 요청 포함) 그대로 둔다."""
    model = type(row)
    found = select(model.post_id).where(model.post_id == row.post_id, model.user_id == row.user_id)
    if (await session.execute(found)).first() is not None:
        return
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        if (await session.execute(found)).first() is None:
            raise


async def record_view(session: AsyncSession, user_id: UUID, post_id: int) -> None:
    await _insert_once(session, PostView(post_id=post_id, user_id=user_id))


async def like(session: AsyncSession, user_id: UUID, post_id: int) -> None:
    await _insert_once(session, PostLike(post_id=post_id, user_id=user_id))


async def unlike(session: AsyncSession, user_id: UUID, post_id: int) -> None:
    await session.execute(
        delete(PostLike).where(PostLike.post_id == post_id, PostLike.user_id == user_id)
    )


async def liked(session: AsyncSession, user_id: UUID, post_id: int) -> bool:
    stmt = select(PostLike.post_id).where(PostLike.post_id == post_id, PostLike.user_id == user_id)
    return (await session.execute(stmt)).first() is not None


async def like_count(session: AsyncSession, post_id: int) -> int:
    stmt = select(func.count()).select_from(PostLike).where(PostLike.post_id == post_id)
    return (await session.execute(stmt)).scalar_one()


async def list_comments(
    session: AsyncSession, user_id: UUID, post_id: int, *, limit: int, after: int | None
) -> tuple[list[CommentRow], bool]:
    """오래된 순(id 순). 지운 댓글은 보이는 답글이 있을 때만 자리로 남긴다."""
    reply = Comment.__table__.alias("reply")
    has_visible_reply = exists(
        select(reply.c.id).where(
            reply.c.parent_id == Comment.id,
            reply.c.is_deleted.is_not(True),
            _not_blocked(user_id, reply.c.author_id),
        )
    )
    stmt = select(
        Comment.id,
        Comment.author_id,
        Comment.parent_id,
        Comment.is_deleted.is_(True).label("is_deleted"),
        Comment.content,
        Comment.author_nickname,
        Comment.created_at,
    ).where(
        Comment.post_id == post_id,
        _not_blocked(user_id, Comment.author_id),
        or_(Comment.is_deleted.is_not(True), has_visible_reply),
    )
    if after is not None:
        stmt = stmt.where(Comment.id > after)
    stmt = stmt.order_by(Comment.id).limit(limit + 1)
    rows = [CommentRow(**r._mapping) for r in await session.execute(stmt)]
    return rows[:limit], len(rows) > limit


async def comment_parent_ok(session: AsyncSession, post_id: int, parent_id: int) -> bool:
    """답글을 달 수 있는 댓글인가: 같은 글의 지우지 않은 원댓글."""
    stmt = select(Comment.id).where(
        Comment.id == parent_id,
        Comment.post_id == post_id,
        Comment.parent_id.is_(None),
        Comment.is_deleted.is_not(True),
    )
    return (await session.execute(stmt)).first() is not None


async def add_comment(
    session: AsyncSession, user_id: UUID, post_id: int, content: str, parent_id: int | None
) -> CommentRow:
    comment = Comment(
        post_id=post_id,
        author_id=user_id,
        author_nickname=await nickname(session, user_id),
        content=content,
        parent_id=parent_id,
    )
    session.add(comment)
    await session.flush()
    await session.refresh(comment, ["created_at"])
    return CommentRow(
        id=comment.id,
        author_id=user_id,
        parent_id=parent_id,
        is_deleted=False,
        content=content,
        author_nickname=comment.author_nickname,
        created_at=comment.created_at,
    )


async def soft_delete_comment(session: AsyncSession, user_id: UUID, comment_id: int) -> bool:
    stmt = (
        update(Comment)
        .where(
            Comment.id == comment_id,
            Comment.author_id == user_id,
            Comment.is_deleted.is_not(True),
        )
        .values(is_deleted=True)
    )
    return cast(CursorResult, await session.execute(stmt)).rowcount > 0


async def comment_target(
    session: AsyncSession, user_id: UUID, comment_id: int, *, include_blocked: bool = False
) -> tuple[int, UUID] | None:
    """(글 id, 작성자). 지운 댓글·지운 글의 댓글은 None.

    차단한 회원의 댓글·글도 None이다(include_blocked면 포함).
    """
    stmt = (
        select(Comment.post_id, Comment.author_id)
        .join(Post, Post.id == Comment.post_id)
        .where(
            Comment.id == comment_id, Comment.is_deleted.is_not(True), Post.is_deleted.is_not(True)
        )
    )
    if not include_blocked:
        stmt = stmt.where(
            _not_blocked(user_id, Comment.author_id), _not_blocked(user_id, Post.user_id)
        )
    row = (await session.execute(stmt)).first()
    return (row.post_id, row.author_id) if row else None


async def post_author(
    session: AsyncSession, user_id: UUID, post_id: int, *, include_blocked: bool = False
) -> UUID | None:
    """지운 글은 None, 차단한 회원의 글도 None(include_blocked 제외)."""
    visible = Post.is_deleted.is_not(True) if include_blocked else _visible_post(user_id)
    stmt = select(Post.user_id).where(Post.id == post_id, visible)
    return (await session.execute(stmt)).scalar_one_or_none()


async def add_report(
    session: AsyncSession,
    user_id: UUID,
    *,
    type_: str,
    title: str,
    content: str,
    target_type: str | None,
    target_id: str | None,
) -> Report:
    # ORM 객체로 넣으면 비운 컬럼(reply_content 등)까지 넣어 컬럼 권한(0013)에 막힌다
    stmt = (
        insert(Report)
        .values(
            id=uuid4(),
            user_id=user_id,
            created_at=datetime.now(UTC),
            type=type_,
            title=title,
            content=content,
            target_type=target_type,
            target_id=target_id,
        )
        .returning(Report)
    )
    return (await session.scalars(stmt)).one()


async def list_reports(
    session: AsyncSession, user_id: UUID, *, limit: int, after: tuple[datetime, UUID] | None
) -> tuple[list[Report], bool]:
    stmt = select(Report).where(Report.user_id == user_id)
    if after is not None:
        stmt = stmt.where(tuple_(Report.created_at, Report.id) < tuple_(*after))
    stmt = stmt.order_by(Report.created_at.desc(), Report.id.desc()).limit(limit + 1)
    rows = list((await session.execute(stmt)).scalars())
    return rows[:limit], len(rows) > limit


async def block(session: AsyncSession, user_id: UUID, blocked: UUID) -> None:
    """이미 차단했으면 그대로 둔다."""
    found = select(UserBlock.id).where(
        UserBlock.user_id == user_id, UserBlock.blocked_user_id == blocked
    )
    if (await session.execute(found)).first() is not None:
        return
    try:
        async with session.begin_nested():
            session.add(
                UserBlock(user_id=user_id, blocked_user_id=blocked, created_at=datetime.now(UTC))
            )
            await session.flush()
    except IntegrityError:
        if (await session.execute(found)).first() is None:
            raise


async def list_blocks(session: AsyncSession, user_id: UUID) -> list[BlockRow]:
    stmt = (
        select(UserBlock.id, User.nickname, UserBlock.created_at)
        .select_from(UserBlock)
        .outerjoin(User, User.id == UserBlock.blocked_user_id)
        .where(UserBlock.user_id == user_id)
        .order_by(UserBlock.created_at.desc(), UserBlock.id.desc())
    )
    return [BlockRow(**r._mapping) for r in await session.execute(stmt)]


async def unblock(session: AsyncSession, user_id: UUID, block_id: int) -> bool:
    stmt = delete(UserBlock).where(UserBlock.id == block_id, UserBlock.user_id == user_id)
    return cast(CursorResult, await session.execute(stmt)).rowcount > 0
