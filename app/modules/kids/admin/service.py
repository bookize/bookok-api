"""키즈 관리자 기능(#50): 통계·문항 분석·회원·신고·글·댓글·팝업.

- 관리자(`users.is_admin`)만 부른다. 확인은 라우터가 하고, DB는 `api_kids_admin` 역할로 쓴다(0014)
- 관리자 지정은 자기 자신을 해제하지 못한다(마지막 관리자가 스스로 잠그지 않게)
- 글 이미지는 숨긴 글이어도 관리자에게 전달한다(신고 확인용)
- 회원 id, 글·댓글 본문, 신고 사유는 로그에 남기지 않는다
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import db
from app.core.config import settings
from app.core.dates import today_kst
from app.integrations.gcs import storage
from app.modules.kids import store
from app.modules.kids.kst import as_utc, kst_day_start

from . import repository
from .repository import TargetRow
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
    LiteracyItem,
    LiteracyItemsResponse,
    LiteracyItemsSummary,
    Metric,
    ReportTarget,
    StatsPeriod,
    UpdateCommentRequest,
    UpdatePopupRequest,
    UpdatePostRequest,
    UpdateReportRequest,
    UpdateUserRequest,
)

# 문항 재검수 기준(옛 get_literacy_item_analytics와 같다)
MIN_ATTEMPTS = 5


class NotFound(Exception):
    """없는 회원·신고·글·댓글·팝업. 404 not_found."""


class CannotChangeSelf(Exception):
    """자기 자신의 관리자 권한은 해제하지 못한다. 400 cannot_change_self."""


@asynccontextmanager
async def _transaction(admin_id: UUID) -> AsyncGenerator[AsyncSession]:
    """관리자 역할 트랜잭션. 키즈 Cloud SQL이 꺼져 있으면 503."""
    await store.require_cloudsql()
    async with db.transaction("api_kids_admin", admin_id) as session:
        yield session


# 통계


def _since(period: StatsPeriod) -> datetime | None:
    days = {"today": 1, "7d": 7, "30d": 30}.get(period)
    if days is None:
        return None
    return kst_day_start(today_kst() - timedelta(days=days - 1))


async def stats(admin_id: UUID, period: StatsPeriod) -> AdminStatsResponse:
    since = _since(period)
    async with _transaction(admin_id) as session:
        counts = {
            name: await repository.count(session, model, since)
            for name, model in repository.STAT_TABLES.items()
        }
        members = await repository.members(session, since)
        kids_members = await repository.kids_members(session, since)
        pending = await repository.pending_reports(session)

    def metric(value: tuple[int, int]) -> Metric:
        return Metric(total=value[0], in_period=value[1])

    return AdminStatsResponse(
        period=period,
        since=since,
        members=metric(members),
        kids_members=metric(kids_members),
        pending_reports=pending,
        **{name: metric(value) for name, value in counts.items()},
    )


def _round(value: Any, digits: int = 1) -> float | None:
    return None if value is None else round(float(value), digits)


def _review_reasons(
    attempts: int, accuracy: float, unsure: float, discrimination: float | None
) -> list[str]:
    if attempts < MIN_ATTEMPTS:
        return []
    reasons = []
    if accuracy < 25:
        reasons.append("정답률 매우 낮음(<25%)")
    if accuracy > 95:
        reasons.append("변별력 낮음(>95%)")
    if unsure >= 30:
        reasons.append("모르겠어요 높음(>=30%)")
    if discrimination is not None and discrimination < 0:
        reasons.append("역변별(음수)")
    return reasons


async def literacy_items(admin_id: UUID, grade_level: int | None) -> LiteracyItemsResponse:
    async with _transaction(admin_id) as session:
        rows = await repository.literacy_items(session, grade_level)
    items: list[LiteracyItem] = []
    for r in rows:
        attempts = int(r.attempt_count)
        accuracy = (_round(r.accuracy_rate) or 0.0) if attempts else 0.0
        unsure = (_round(r.unsure_rate) or 0.0) if attempts else 0.0
        high, low = _round(r.high_accuracy), _round(r.low_accuracy)
        discrimination = (
            round((high - low) / 100, 2) if high is not None and low is not None else None
        )
        reasons = _review_reasons(attempts, accuracy, unsure, discrimination)
        items.append(
            LiteracyItem(
                question_id=r.question_id,
                grade_level=r.grade_level,
                passage_title=r.passage_title,
                area=r.area,
                question_type=r.question_type,
                question=r.question,
                attempt_count=attempts,
                accuracy_rate=accuracy,
                unsure_rate=unsure,
                avg_time_sec=(_round(r.avg_time_sec) or 0.0) if attempts else 0.0,
                discrimination_index=discrimination,
                needs_review=bool(reasons),
                review_reasons=reasons,
            )
        )
    items.sort(key=lambda i: (not i.needs_review, -i.attempt_count, i.grade_level or 0, i.area))
    tested = [i for i in items if i.attempt_count > 0]

    def avg(values: list[float]) -> float:
        return round(sum(values) / len(values), 1) if values else 0.0

    return LiteracyItemsResponse(
        summary=LiteracyItemsSummary(
            total_responses=sum(i.attempt_count for i in items),
            unique_items_tested=len(tested),
            total_verified_items=len(items),
            avg_accuracy_rate=avg([i.accuracy_rate for i in tested]),
            avg_unsure_rate=avg([i.unsure_rate for i in tested]),
            flagged_count=sum(1 for i in items if i.needs_review),
        ),
        items=items,
    )


# 회원


def _user(r: Any) -> AdminUser:
    return AdminUser(
        id=r.id,
        nickname=r.nickname,
        auth_provider=r.auth_provider,
        is_admin=bool(r.is_admin),
        child_count=r.child_count,
        post_count=r.post_count,
        created_at=as_utc(r.created_at),
        deleted_at=as_utc(r.deleted_at) if r.deleted_at else None,
    )


async def list_users(admin_id: UUID, query: ListUsersQuery) -> AdminUserListResponse:
    async with _transaction(admin_id) as session:
        rows, total = await repository.list_users(
            session, q=query.q, is_admin=query.is_admin, page=query.page
        )
    return AdminUserListResponse(items=[_user(r) for r in rows], page=query.page, total=total)


async def update_user(admin_id: UUID, user_id: UUID, req: UpdateUserRequest) -> AdminUser:
    if user_id == admin_id and not req.is_admin:
        raise CannotChangeSelf
    async with _transaction(admin_id) as session:
        if not await repository.set_admin(session, user_id, req.is_admin):
            raise NotFound
        row = await repository.get_user(session, user_id)
    return _user(row)


# 신고·문의


def _target(row: Any, posts: dict[int, TargetRow], comments: dict[int, TargetRow]):
    if row.target_id is None or not row.target_id.isdigit():
        return None
    found = (posts if row.target_type == "post" else comments).get(int(row.target_id))
    if found is None:
        return None
    return ReportTarget(**found.__dict__)


def _report(row: Any, posts: dict[int, TargetRow], comments: dict[int, TargetRow]) -> AdminReport:
    return AdminReport(
        id=row.id,
        type=row.type,
        title=row.title,
        content=row.content,
        reporter_id=row.user_id,
        reporter_nickname=row.reporter_nickname,
        target_type=row.target_type,
        target=_target(row, posts, comments),
        status=row.status,
        reply_content=row.reply_content,
        created_at=as_utc(row.created_at),
        updated_at=as_utc(row.updated_at),
    )


async def _with_targets(session: AsyncSession, rows: list[Any]) -> list[AdminReport]:
    post_ids = [r.target_id for r in rows if r.target_type == "post" and r.target_id]
    comment_ids = [r.target_id for r in rows if r.target_type == "comment" and r.target_id]
    posts, comments = await repository.report_targets(session, post_ids, comment_ids)
    return [_report(r, posts, comments) for r in rows]


async def list_reports(admin_id: UUID, query: ListReportsQuery) -> AdminReportListResponse:
    async with _transaction(admin_id) as session:
        rows, total = await repository.list_reports(
            session, status=query.status, type_=query.type, page=query.page
        )
        items = await _with_targets(session, rows)
    return AdminReportListResponse(items=items, page=query.page, total=total)


async def update_report(admin_id: UUID, report_id: UUID, req: UpdateReportRequest) -> AdminReport:
    """처리 상태와 답변을 바꾼다. 신고자는 내 신고 목록에서 본다. 대상 글 숨김은 따로 한다."""
    async with _transaction(admin_id) as session:
        if not await repository.update_report(
            session, report_id, status=req.status, reply_content=req.reply_content
        ):
            raise NotFound
        row = await repository.get_report(session, report_id)
        return (await _with_targets(session, [row]))[0]


# 글·댓글


def _image_path(post_id: int) -> str:
    return f"/api/v1/kids/admin/posts/{post_id}/image"


def _post(r: Any) -> AdminPost:
    return AdminPost(
        id=r.id,
        category=r.category,
        title=r.title,
        content=r.content,
        author_id=r.user_id,
        author_nickname=r.author_nickname,
        is_notice=bool(r.is_notice),
        is_deleted=bool(r.is_deleted),
        image_url=_image_path(r.id) if r.image_url else None,
        view_count=r.view_count,
        like_count=r.like_count,
        comment_count=r.comment_count,
        report_count=r.report_count,
        created_at=as_utc(r.created_at),
    )


async def list_posts(admin_id: UUID, query: ListPostsQuery) -> AdminPostListResponse:
    async with _transaction(admin_id) as session:
        rows, total = await repository.list_posts(
            session,
            q=query.q,
            category=query.category,
            is_notice=query.is_notice,
            is_deleted=query.is_deleted,
            page=query.page,
        )
    return AdminPostListResponse(items=[_post(r) for r in rows], page=query.page, total=total)


async def get_post(admin_id: UUID, post_id: int) -> AdminPost:
    async with _transaction(admin_id) as session:
        row = await repository.get_post(session, post_id)
    if row is None:
        raise NotFound
    return _post(row)


async def create_notice(admin_id: UUID, req: CreateNoticeRequest) -> AdminPost:
    async with _transaction(admin_id) as session:
        post_id = await repository.add_notice(
            session, admin_id, category=req.category, title=req.title, content=req.content
        )
        row = await repository.get_post(session, post_id)
    return _post(row)


async def update_post(admin_id: UUID, post_id: int, req: UpdatePostRequest) -> AdminPost:
    values = req.model_dump(include={"is_notice", "is_deleted"}, exclude_none=True)
    async with _transaction(admin_id) as session:
        if not await repository.update_post(session, post_id, values):
            raise NotFound
        row = await repository.get_post(session, post_id)
    return _post(row)


async def post_image(admin_id: UUID, post_id: int) -> tuple[bytes, str]:
    """숨긴 글의 이미지도 준다. 이미지가 없거나 버킷 밖 주소면 NotFound."""
    async with _transaction(admin_id) as session:
        image_url = await repository.post_image(session, post_id)
    bucket = settings.kids_community_bucket
    prefix = f"gs://{bucket}/"
    if not bucket or not image_url or not image_url.startswith(prefix):
        raise NotFound
    found = await storage.download(bucket, image_url.removeprefix(prefix))
    if found is None:
        raise NotFound
    return found


def _comment(r: Any) -> AdminComment:
    return AdminComment(
        id=r.id,
        post_id=r.post_id,
        post_title=r.post_title,
        parent_id=r.parent_id,
        content=r.content,
        author_id=r.author_id,
        author_nickname=r.author_nickname,
        is_deleted=bool(r.is_deleted),
        report_count=r.report_count,
        created_at=as_utc(r.created_at),
    )


async def list_comments(admin_id: UUID, query: ListCommentsQuery) -> AdminCommentListResponse:
    async with _transaction(admin_id) as session:
        rows, total = await repository.list_comments(
            session, post_id=query.post_id, is_deleted=query.is_deleted, page=query.page
        )
    return AdminCommentListResponse(items=[_comment(r) for r in rows], page=query.page, total=total)


async def update_comment(
    admin_id: UUID, comment_id: int, req: UpdateCommentRequest
) -> AdminComment:
    async with _transaction(admin_id) as session:
        if not await repository.set_comment_deleted(session, comment_id, req.is_deleted):
            raise NotFound
        row = await repository.get_comment(session, comment_id)
    return _comment(row)


# 팝업


def _popup(r: Any) -> AdminPopup:
    return AdminPopup(
        id=r.id,
        title=r.title,
        content=r.content,
        image_url=r.image_url,
        link_url=r.link_url,
        is_active=bool(r.is_active),
        expires_at=as_utc(r.expires_at) if r.expires_at else None,
        created_at=as_utc(r.created_at),
    )


def _popup_values(req: CreatePopupRequest | UpdatePopupRequest, fields: set[str]) -> dict:
    values: dict[str, Any] = {name: getattr(req, name) for name in fields}
    for name in ("image_url", "link_url"):
        if values.get(name) is not None:
            values[name] = str(values[name])
    if (expires_at := values.get("expires_at")) is not None:
        values["expires_at"] = expires_at.astimezone(UTC)
    return values


async def list_popups(admin_id: UUID) -> AdminPopupListResponse:
    async with _transaction(admin_id) as session:
        rows = await repository.list_popups(session)
    return AdminPopupListResponse(items=[_popup(r) for r in rows])


async def create_popup(admin_id: UUID, req: CreatePopupRequest) -> AdminPopup:
    values = _popup_values(req, set(CreatePopupRequest.model_fields))
    async with _transaction(admin_id) as session:
        popup_id = await repository.add_popup(session, values)
        row = await repository.get_popup(session, popup_id)
    return _popup(row)


async def update_popup(admin_id: UUID, popup_id: UUID, req: UpdatePopupRequest) -> AdminPopup:
    values = _popup_values(req, set(req.model_fields_set))
    async with _transaction(admin_id) as session:
        if not await repository.update_popup(session, popup_id, values):
            raise NotFound
        row = await repository.get_popup(session, popup_id)
    return _popup(row)
