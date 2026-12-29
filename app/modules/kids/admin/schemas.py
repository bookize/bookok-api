"""키즈 관리자 API 스키마(/api/v1/kids/admin/*, #50). 관리자(`users.is_admin`)만 부른다.

옛 키즈 웹 관리자(Supabase 직접 조회)의 회원·신고·글·댓글·팝업·통계 메뉴를 옮긴다(도서 메뉴는
뺐다). 응답의 글·댓글 본문, 신고 사유, 회원 정보는 로그에 남기지 않는다.
"""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AnyHttpUrl, Field, StringConstraints, model_validator

from app.core.schema import CamelModel

# 커뮤니티 글쓰기 분류(community/schemas.py의 Category와 같다. 하위 기능 간 import 금지라 따로 둔다)
Category = Literal["유아동 독서 고민", "유아동 교육 고민", "자유게시판"]
ReportStatus = Literal["pending", "resolved", "rejected"]
StatsPeriod = Literal["today", "7d", "30d", "all"]

PAGE_SIZE = 20
MAX_PAGE = 500
NOTICE_AUTHOR = "북콕 운영팀"

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
PostContent = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)
]
Reply = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Search = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
Page = Annotated[int, Field(ge=1, le=MAX_PAGE)]


class PageInfo(CamelModel):
    page: int
    total: int
    """조건에 맞는 전체 건수(쪽당 20개)"""


# 통계


class Metric(CamelModel):
    total: int
    in_period: int
    """기간(period) 안에 생긴 건수. period=all이면 total과 같다"""


class StatsQuery(CamelModel):
    period: StatsPeriod = "7d"
    """today: 오늘(한국 시간 0시부터), 7d·30d: 오늘을 포함한 7·30일, all: 전체"""


class AdminStatsResponse(CamelModel):
    """우리 DB의 건수 집계. 옛 통계의 방문·사용 시간은 없다(버린 사용 기록 표를 읽던 숫자)."""

    period: StatsPeriod
    since: datetime | None
    """기간 시작 시각(UTC). period=all이면 null"""
    members: Metric
    """탈퇴 유예 중인 회원은 빼고 센다. 성인 앱·웹 회원도 들어 있다"""
    kids_members: Metric
    """자녀를 한 명 이상 등록한 회원. inPeriod는 기간 안에 가입한 회원 중에서 센다"""
    children: Metric
    read_books: Metric
    literacy_assessments: Metric
    posts: Metric
    comments: Metric
    reports: Metric
    pending_reports: int
    """처리 대기 중인 신고·문의(기간과 무관)"""


class LiteracyItemsQuery(CamelModel):
    grade_level: int | None = Field(None, ge=0, le=6)
    """0: 유아, 1~6: 초등 학년. 없으면 전체"""


class LiteracyItem(CamelModel):
    question_id: UUID
    grade_level: int | None
    passage_title: str | None
    area: str
    question_type: str
    question: str
    attempt_count: int
    accuracy_rate: float
    """백분율(소수 첫째 자리). 응답이 없으면 0"""
    unsure_rate: float
    avg_time_sec: float
    discrimination_index: float | None
    """상위(총점 70 이상)·하위 집단 정답률 차이(-1~1). 한쪽 집단 응답이 없으면 null"""
    needs_review: bool
    """응답 5건 이상이고 정답률 <25%·>95%, 모르겠어요 ≥30%, 변별도 음수 중 하나면 true"""
    review_reasons: list[str]


class LiteracyItemsSummary(CamelModel):
    total_responses: int
    unique_items_tested: int
    total_verified_items: int
    avg_accuracy_rate: float
    avg_unsure_rate: float
    flagged_count: int


class LiteracyItemsResponse(CamelModel):
    """검수된 문항별 응답 분석(옛 `get_literacy_item_analytics`). 재검수 필요 문항이 먼저 온다."""

    summary: LiteracyItemsSummary
    items: list[LiteracyItem]


# 회원


class ListUsersQuery(CamelModel):
    q: Search | None = None
    """닉네임에 들어 있는 회원(대소문자 구분 없음)"""
    is_admin: bool | None = None
    page: Page = 1


class AdminUser(CamelModel):
    id: UUID
    nickname: str | None
    auth_provider: str
    """google, apple, kakao 등 가입 경로"""
    is_admin: bool
    child_count: int
    post_count: int
    created_at: datetime
    deleted_at: datetime | None
    """탈퇴 유예 중이면 요청 시각"""


class AdminUserListResponse(PageInfo):
    """가입 최신순."""

    items: list[AdminUser]


class UpdateUserRequest(CamelModel):
    is_admin: bool


# 신고·문의


class ListReportsQuery(CamelModel):
    status: ReportStatus | None = None
    type: Literal["report", "inquiry"] | None = None
    page: Page = 1


class ReportTarget(CamelModel):
    """신고한 글·댓글의 지금 상태. 대상이 사라졌으면(탈퇴로 지워짐 등) 신고의 `target`이 null."""

    post_id: int
    comment_id: int | None
    """댓글 신고면 댓글 id"""
    post_title: str
    """글 제목(댓글 신고면 그 댓글이 달린 글)"""
    content: str
    """신고한 글 본문 또는 댓글 내용"""
    author_id: UUID
    author_nickname: str
    is_deleted: bool


class AdminReport(CamelModel):
    id: UUID
    type: str
    title: str
    content: str
    reporter_id: UUID
    reporter_nickname: str | None
    target_type: str | None
    target: ReportTarget | None
    status: ReportStatus
    reply_content: str | None
    created_at: datetime
    updated_at: datetime


class AdminReportListResponse(PageInfo):
    """대기 중인 것이 먼저, 그다음 최신순."""

    items: list[AdminReport]


class UpdateReportRequest(CamelModel):
    """처리(resolved)는 답변이 필요하고, 반려(rejected)는 답변을 함께 남길 수 있다."""

    status: Literal["resolved", "rejected"]
    reply_content: Reply | None = None

    @model_validator(mode="after")
    def _reply(self) -> Self:
        if self.status == "resolved" and self.reply_content is None:
            raise ValueError("처리에는 답변이 필요합니다.")
        return self


# 글·댓글


class ListPostsQuery(CamelModel):
    q: Search | None = None
    """제목·본문에 들어 있는 글"""
    category: Category | None = None
    is_notice: bool | None = None
    is_deleted: bool | None = None
    page: Page = 1


class AdminPost(CamelModel):
    id: int
    category: str
    title: str
    content: str
    author_id: UUID
    author_nickname: str
    is_notice: bool
    is_deleted: bool
    image_url: str | None
    """관리자 이미지 경로(`/api/v1/kids/admin/posts/{id}/image`). 없으면 null"""
    view_count: int
    like_count: int
    comment_count: int
    """지운 댓글도 센다"""
    report_count: int
    created_at: datetime


class AdminPostListResponse(PageInfo):
    """최신순. 지운 글도 들어 있다."""

    items: list[AdminPost]


class CreateNoticeRequest(CamelModel):
    """공지 글. 작성자는 '북콕 운영팀'으로 보이고 커뮤니티 목록 맨 위에 온다."""

    category: Category
    title: Title
    content: PostContent


class UpdatePostRequest(CamelModel):
    is_notice: bool | None = None
    is_deleted: bool | None = None
    """true면 숨김, false면 복구"""

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.is_notice is None and self.is_deleted is None:
            raise ValueError("isNotice나 isDeleted 중 하나는 보냅니다.")
        return self


class ListCommentsQuery(CamelModel):
    post_id: int | None = Field(None, ge=1)
    is_deleted: bool | None = None
    page: Page = 1


class AdminComment(CamelModel):
    id: int
    post_id: int
    post_title: str
    parent_id: int | None
    content: str
    author_id: UUID
    author_nickname: str
    is_deleted: bool
    report_count: int
    created_at: datetime


class AdminCommentListResponse(PageInfo):
    """최신순. 지운 댓글도 들어 있다."""

    items: list[AdminComment]


class UpdateCommentRequest(CamelModel):
    is_deleted: bool
    """true면 숨김, false면 복구"""


# 팝업

PopupContent = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class AdminPopup(CamelModel):
    id: UUID
    title: str
    content: str | None
    image_url: str | None
    link_url: str | None
    is_active: bool
    expires_at: datetime | None
    created_at: datetime


class AdminPopupListResponse(CamelModel):
    """최신순. 앱은 사용 중이고 만료되지 않은 것 중 가장 최근 하나를 보여 준다."""

    items: list[AdminPopup]


def _check_popup(image_url: AnyHttpUrl | None, link_url: AnyHttpUrl | None, expires_at) -> None:
    for url in (image_url, link_url):
        if url is not None and url.scheme != "https":
            raise ValueError("주소는 https만 받습니다.")
    if expires_at is not None and expires_at.tzinfo is None:
        raise ValueError("expiresAt에는 시간대가 필요합니다.")


class CreatePopupRequest(CamelModel):
    title: Title
    content: PopupContent | None = None
    image_url: AnyHttpUrl | None = None
    """앱이 직접 여는 https 이미지 주소"""
    link_url: AnyHttpUrl | None = None
    """누르면 열 https 주소"""
    is_active: bool = True
    expires_at: datetime | None = None
    """이 시각이 지나면 앱에 보이지 않는다. 없으면 끌 때까지"""

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_popup(self.image_url, self.link_url, self.expires_at)
        return self


class UpdatePopupRequest(CamelModel):
    """보낸 필드만 바꾼다. content·imageUrl·linkUrl·expiresAt은 null을 보내면 지운다."""

    title: Title | None = None
    content: PopupContent | None = None
    image_url: AnyHttpUrl | None = None
    link_url: AnyHttpUrl | None = None
    is_active: bool | None = None
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("바꿀 필드를 하나 이상 보냅니다.")
        for name in ("title", "is_active"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name}은 null로 바꿀 수 없습니다.")
        _check_popup(self.image_url, self.link_url, self.expires_at)
        return self
