"""관리자 조회·수정(`api_kids_admin` 역할, 0014).

역할의 컬럼 권한에 맞춰 필요한 컬럼만 고른다(ORM 객체 전체를 읽으면 권한 밖 컬럼까지 읽는다).
회원 id, 글·댓글 본문, 신고 사유는 로그에 남기지 않는다.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    Float,
    String,
    and_,
    case,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy import (
    cast as sql_cast,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.users import User
from app.modules.kids.models import (
    Child,
    Comment,
    LiteracyAssessment,
    LiteracyItemResponse,
    LiteracyPassage,
    LiteracyQuestion,
    Popup,
    Post,
    PostLike,
    PostView,
    ReadBook,
    Report,
)

from .schemas import NOTICE_AUTHOR, PAGE_SIZE


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _contains(column: Any, q: str) -> ColumnElement[bool]:
    return func.lower(column).like(f"%{_escape_like(q.lower())}%", escape="\\")


async def _page(session: AsyncSession, stmt: Any, page: int) -> tuple[list[Any], int]:
    total = (
        await session.execute(select(func.count()).select_from(stmt.order_by(None).subquery()))
    ).scalar_one()
    rows = list(await session.execute(stmt.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)))
    return rows, total


# 통계


async def count(
    session: AsyncSession, model: Any, since: datetime | None, *where: Any
) -> tuple[int, int]:
    """(전체, since 이후 생긴) 건수."""
    recent = func.count()
    if since is not None:
        recent = recent.filter(model.created_at >= since)
    stmt = select(func.count(), recent).select_from(model).where(*where)
    total, in_period = (await session.execute(stmt)).one()
    return total, in_period


async def members(session: AsyncSession, since: datetime | None) -> tuple[int, int]:
    return await count(session, User, since, User.deleted_at.is_(None))


async def kids_members(session: AsyncSession, since: datetime | None) -> tuple[int, int]:
    has_child = select(Child.id).where(Child.parent_id == User.id).exists()
    return await count(session, User, since, User.deleted_at.is_(None), has_child)


async def pending_reports(session: AsyncSession) -> int:
    stmt = select(func.count()).select_from(Report).where(Report.status == "pending")
    return (await session.execute(stmt)).scalar_one()


STAT_TABLES: dict[str, Any] = {
    "children": Child,
    "read_books": ReadBook,
    "literacy_assessments": LiteracyAssessment,
    "posts": Post,
    "comments": Comment,
    "reports": Report,
}


def _pct(condition: ColumnElement[bool]) -> ColumnElement[float]:
    return func.avg(case((condition, 100.0), else_=0.0))


async def literacy_items(session: AsyncSession, grade_level: int | None) -> list[Any]:
    """검수된 문항별 응답 집계. 반올림·판정은 서비스가 한다."""
    grade = func.coalesce(LiteracyQuestion.grade_level, LiteracyPassage.grade_level)
    correct = LiteracyItemResponse.is_correct.is_(True)
    high = LiteracyItemResponse.total_score >= 70
    stmt = (
        select(
            LiteracyQuestion.id.label("question_id"),
            grade.label("grade_level"),
            LiteracyPassage.title.label("passage_title"),
            LiteracyQuestion.area,
            LiteracyQuestion.question_type,
            LiteracyQuestion.question,
            func.count(LiteracyItemResponse.id).label("attempt_count"),
            _pct(correct).label("accuracy_rate"),
            _pct(LiteracyItemResponse.unsure.is_(True)).label("unsure_rate"),
            func.avg(sql_cast(LiteracyItemResponse.time_spent_sec, Float)).label("avg_time_sec"),
            func.avg(case((and_(high, correct), 100.0), (high, 0.0))).label("high_accuracy"),
            func.avg(
                case((and_(~high, correct), 100.0), (LiteracyItemResponse.total_score < 70, 0.0))
            ).label("low_accuracy"),
        )
        .select_from(LiteracyQuestion)
        .outerjoin(LiteracyPassage, LiteracyPassage.id == LiteracyQuestion.passage_id)
        .outerjoin(LiteracyItemResponse, LiteracyItemResponse.question_id == LiteracyQuestion.id)
        .where(LiteracyQuestion.is_verified.is_(True))
        .group_by(
            LiteracyQuestion.id,
            grade,
            LiteracyPassage.title,
            LiteracyQuestion.area,
            LiteracyQuestion.question_type,
            LiteracyQuestion.question,
        )
    )
    if grade_level is not None:
        stmt = stmt.where(grade == grade_level)
    return list(await session.execute(stmt))


# 회원


def _user_columns() -> tuple[Any, ...]:
    child_count = (
        select(func.count()).select_from(Child).where(Child.parent_id == User.id).scalar_subquery()
    )
    post_count = (
        select(func.count()).select_from(Post).where(Post.user_id == User.id).scalar_subquery()
    )
    return (
        User.id,
        User.nickname,
        User.auth_provider,
        User.is_admin,
        User.created_at,
        User.deleted_at,
        child_count.label("child_count"),
        post_count.label("post_count"),
    )


async def list_users(
    session: AsyncSession, *, q: str | None, is_admin: bool | None, page: int
) -> tuple[list[Any], int]:
    stmt = select(*_user_columns())
    if q is not None:
        stmt = stmt.where(_contains(User.nickname, q))
    if is_admin is not None:
        stmt = stmt.where(User.is_admin.is_(is_admin))
    stmt = stmt.order_by(User.created_at.desc(), User.id.desc())
    return await _page(session, stmt, page)


async def get_user(session: AsyncSession, user_id: UUID) -> Any | None:
    return (await session.execute(select(*_user_columns()).where(User.id == user_id))).first()


async def set_admin(session: AsyncSession, user_id: UUID, is_admin: bool) -> bool:
    stmt = update(User).where(User.id == user_id).values(is_admin=is_admin)
    return cast(CursorResult, await session.execute(stmt)).rowcount > 0


# 신고·문의


@dataclass(frozen=True)
class TargetRow:
    post_id: int
    comment_id: int | None
    post_title: str
    content: str
    author_id: UUID
    author_nickname: str
    is_deleted: bool


def _report_select() -> Any:
    return select(
        Report.id,
        Report.type,
        Report.title,
        Report.content,
        Report.user_id,
        User.nickname.label("reporter_nickname"),
        Report.target_type,
        Report.target_id,
        Report.status,
        Report.reply_content,
        Report.created_at,
        Report.updated_at,
    ).outerjoin(User, User.id == Report.user_id)


async def list_reports(
    session: AsyncSession, *, status: str | None, type_: str | None, page: int
) -> tuple[list[Any], int]:
    stmt = _report_select()
    if status is not None:
        stmt = stmt.where(Report.status == status)
    if type_ is not None:
        stmt = stmt.where(Report.type == type_)
    pending_first = case((Report.status == "pending", 0), else_=1)
    stmt = stmt.order_by(pending_first, Report.created_at.desc(), Report.id.desc())
    return await _page(session, stmt, page)


def _ids(values: list[str]) -> list[int]:
    return [int(v) for v in values if v.isdigit()]


async def report_targets(
    session: AsyncSession, post_ids: list[str], comment_ids: list[str]
) -> tuple[dict[int, TargetRow], dict[int, TargetRow]]:
    """신고 대상 글·댓글(id 문자열)의 지금 상태. 없는 대상은 빠진다."""
    posts: dict[int, TargetRow] = {}
    comments: dict[int, TargetRow] = {}
    if ids := _ids(post_ids):
        stmt = select(
            Post.id,
            Post.title,
            Post.content,
            Post.user_id,
            Post.author_nickname,
            Post.is_deleted.is_(True).label("is_deleted"),
        ).where(Post.id.in_(ids))
        for r in await session.execute(stmt):
            posts[r.id] = TargetRow(
                post_id=r.id,
                comment_id=None,
                post_title=r.title,
                content=r.content,
                author_id=r.user_id,
                author_nickname=r.author_nickname,
                is_deleted=bool(r.is_deleted),
            )
    if ids := _ids(comment_ids):
        stmt = (
            select(
                Comment.id,
                Comment.post_id,
                Post.title,
                Comment.content,
                Comment.author_id,
                Comment.author_nickname,
                Comment.is_deleted.is_(True).label("is_deleted"),
            )
            .join(Post, Post.id == Comment.post_id)
            .where(Comment.id.in_(ids))
        )
        for r in await session.execute(stmt):
            comments[r.id] = TargetRow(
                post_id=r.post_id,
                comment_id=r.id,
                post_title=r.title,
                content=r.content,
                author_id=r.author_id,
                author_nickname=r.author_nickname,
                is_deleted=bool(r.is_deleted),
            )
    return posts, comments


async def update_report(
    session: AsyncSession, report_id: UUID, *, status: str, reply_content: str | None
) -> bool:
    stmt = (
        update(Report)
        .where(Report.id == report_id)
        .values(status=status, reply_content=reply_content, updated_at=datetime.now(UTC))
    )
    return cast(CursorResult, await session.execute(stmt)).rowcount > 0


async def get_report(session: AsyncSession, report_id: UUID) -> Any | None:
    stmt = _report_select().where(Report.id == report_id)
    return (await session.execute(stmt)).first()


# 글·댓글


def _count_of(model: Any, column: Any) -> ColumnElement[int]:
    return select(func.count()).select_from(model).where(column == Post.id).scalar_subquery()


def _report_count(target_type: str, id_column: Any) -> ColumnElement[int]:
    return (
        select(func.count())
        .select_from(Report)
        .where(
            Report.target_type == target_type,
            Report.target_id == sql_cast(id_column, String),
        )
        .scalar_subquery()
    )


def _post_columns() -> tuple[Any, ...]:
    return (
        Post.id,
        Post.category,
        Post.title,
        Post.content,
        Post.user_id,
        Post.author_nickname,
        Post.is_notice.is_(True).label("is_notice"),
        Post.is_deleted.is_(True).label("is_deleted"),
        Post.image_url,
        _count_of(PostView, PostView.post_id).label("view_count"),
        _count_of(PostLike, PostLike.post_id).label("like_count"),
        _count_of(Comment, Comment.post_id).label("comment_count"),
        _report_count("post", Post.id).label("report_count"),
        Post.created_at,
    )


async def list_posts(
    session: AsyncSession,
    *,
    q: str | None,
    category: str | None,
    is_notice: bool | None,
    is_deleted: bool | None,
    page: int,
) -> tuple[list[Any], int]:
    stmt = select(*_post_columns())
    if q is not None:
        stmt = stmt.where(or_(_contains(Post.title, q), _contains(Post.content, q)))
    if category is not None:
        stmt = stmt.where(Post.category == category)
    if is_notice is not None:
        stmt = stmt.where(Post.is_notice.is_(True) if is_notice else Post.is_notice.is_not(True))
    if is_deleted is not None:
        stmt = stmt.where(Post.is_deleted.is_(True) if is_deleted else Post.is_deleted.is_not(True))
    stmt = stmt.order_by(Post.created_at.desc(), Post.id.desc())
    return await _page(session, stmt, page)


async def get_post(session: AsyncSession, post_id: int) -> Any | None:
    return (await session.execute(select(*_post_columns()).where(Post.id == post_id))).first()


async def post_image(session: AsyncSession, post_id: int) -> str | None:
    stmt = select(Post.image_url).where(Post.id == post_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def add_notice(
    session: AsyncSession, admin_id: UUID, *, category: str, title: str, content: str
) -> int:
    stmt = (
        insert(Post)
        .values(
            user_id=admin_id,
            category=category,
            title=title,
            content=content,
            author_nickname=NOTICE_AUTHOR,
            is_notice=True,
        )
        .returning(Post.id)
    )
    return (await session.execute(stmt)).scalar_one()


async def update_post(session: AsyncSession, post_id: int, values: dict[str, bool]) -> bool:
    stmt = update(Post).where(Post.id == post_id).values(**values)
    return cast(CursorResult, await session.execute(stmt)).rowcount > 0


def _comment_columns() -> tuple[Any, ...]:
    return (
        Comment.id,
        Comment.post_id,
        Post.title.label("post_title"),
        Comment.parent_id,
        Comment.content,
        Comment.author_id,
        Comment.author_nickname,
        Comment.is_deleted.is_(True).label("is_deleted"),
        _report_count("comment", Comment.id).label("report_count"),
        Comment.created_at,
    )


async def list_comments(
    session: AsyncSession, *, post_id: int | None, is_deleted: bool | None, page: int
) -> tuple[list[Any], int]:
    stmt = select(*_comment_columns()).join(Post, Post.id == Comment.post_id)
    if post_id is not None:
        stmt = stmt.where(Comment.post_id == post_id)
    if is_deleted is not None:
        stmt = stmt.where(
            Comment.is_deleted.is_(True) if is_deleted else Comment.is_deleted.is_not(True)
        )
    stmt = stmt.order_by(Comment.created_at.desc(), Comment.id.desc())
    return await _page(session, stmt, page)


async def get_comment(session: AsyncSession, comment_id: int) -> Any | None:
    stmt = (
        select(*_comment_columns())
        .join(Post, Post.id == Comment.post_id)
        .where(Comment.id == comment_id)
    )
    return (await session.execute(stmt)).first()


async def set_comment_deleted(session: AsyncSession, comment_id: int, is_deleted: bool) -> bool:
    stmt = update(Comment).where(Comment.id == comment_id).values(is_deleted=is_deleted)
    return cast(CursorResult, await session.execute(stmt)).rowcount > 0


# 팝업

POPUP_COLUMNS = (
    Popup.id,
    Popup.title,
    Popup.content,
    Popup.image_url,
    Popup.link_url,
    Popup.is_active,
    Popup.expires_at,
    Popup.created_at,
)


async def list_popups(session: AsyncSession) -> list[Any]:
    stmt = select(*POPUP_COLUMNS).order_by(Popup.created_at.desc(), Popup.id.desc())
    return list(await session.execute(stmt))


async def get_popup(session: AsyncSession, popup_id: UUID) -> Any | None:
    return (await session.execute(select(*POPUP_COLUMNS).where(Popup.id == popup_id))).first()


async def add_popup(session: AsyncSession, values: dict[str, Any]) -> UUID:
    popup_id = uuid4()
    await session.execute(insert(Popup).values(id=popup_id, **values))
    return popup_id


async def update_popup(session: AsyncSession, popup_id: UUID, values: dict[str, Any]) -> bool:
    stmt = update(Popup).where(Popup.id == popup_id).values(**values)
    return cast(CursorResult, await session.execute(stmt)).rowcount > 0
