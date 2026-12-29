"""키즈 커뮤니티 API 스키마(/api/v1/kids/posts·comments·reports·blocks, #50 7번).

글·댓글은 모든 회원에게 공개되고 작성자는 닉네임만 보인다(회원 id는 내보내지 않는다). 글·댓글 본문,
신고 사유는 로그에 남기지 않는다.
"""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from app.core.schema import CamelModel

# 옛 키즈 앱의 글쓰기 분류. 공지는 관리자 API가 쓴다
Category = Literal["유아동 독서 고민", "유아동 교육 고민", "자유게시판"]
PostSort = Literal["latest", "popular"]

PAGE_SIZE = 20
MAX_PAGE = 100
PREVIEW_LENGTH = 100
COMMENT_DEFAULT_LIMIT = 50
COMMENT_MAX_LIMIT = 100
REPORT_DEFAULT_LIMIT = 20
REPORT_MAX_LIMIT = 50

# 올린 이미지 키(`POST /community/images`의 응답). 서버가 만든 이름만 받는다
ImageKey = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}\.(jpg|png)$")]


Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
PostContent = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)
]
CommentContent = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]
ReportContent = CommentContent
ReportTitle = Title


class ListPostsQuery(CamelModel):
    category: Category | None = None
    sort: PostSort = "latest"
    """latest: 최신순, popular: 조회수순. 둘 다 공지가 먼저 온다"""
    q: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)] | None
    ) = None
    """제목·본문에 들어 있는 글(대소문자 구분 없음)"""
    page: int = Field(1, ge=1, le=MAX_PAGE)


class CreatePostRequest(CamelModel):
    category: Category
    title: Title
    content: PostContent
    image_key: ImageKey | None = None


class PostSummary(CamelModel):
    id: int
    category: str
    title: str
    preview: str
    """본문 앞 100자"""
    author_nickname: str
    is_notice: bool
    is_mine: bool
    has_image: bool
    view_count: int
    """조회한 회원 수(회원당 한 번)"""
    like_count: int
    comment_count: int
    """지우지 않은 댓글 수"""
    created_at: datetime


class PostListResponse(CamelModel):
    """한 쪽 20개. 지운 글과 내가 차단한 회원의 글은 빠진다."""

    items: list[PostSummary]
    page: int
    has_next: bool


class PostDetail(PostSummary):
    content: str
    image_url: str | None
    """이미지 경로(`/api/v1/kids/posts/{id}/image`, 로그인·App Check 헤더로 받는다). 없으면 null"""
    liked_by_me: bool


class LikeResponse(CamelModel):
    liked: bool
    like_count: int


class ListCommentsQuery(CamelModel):
    limit: int = Field(COMMENT_DEFAULT_LIMIT, ge=1, le=COMMENT_MAX_LIMIT)
    cursor: int | None = Field(None, ge=1)
    """앞 쪽 응답의 nextCursor"""


class CreateCommentRequest(CamelModel):
    content: CommentContent
    parent_id: int | None = Field(None, ge=1)
    """답글이면 같은 글의 댓글 id(답글의 답글은 받지 않는다)"""


class CommentItem(CamelModel):
    id: int
    parent_id: int | None
    is_deleted: bool
    """지운 댓글은 답글이 남아 있을 때만 자리로 보인다(content·authorNickname null)"""
    content: str | None
    author_nickname: str | None
    is_mine: bool
    created_at: datetime


class CommentListResponse(CamelModel):
    """오래된 순. 내가 차단한 회원의 댓글은 빠진다."""

    items: list[CommentItem]
    next_cursor: int | None


class CreateReportRequest(CamelModel):
    """신고(`report`)는 대상 글·댓글과 사유, 문의(`inquiry`)는 제목과 내용."""

    type: Literal["report", "inquiry"] = "report"
    target_type: Literal["post", "comment"] | None = None
    target_id: int | None = Field(None, ge=1)
    title: ReportTitle | None = None
    content: ReportContent
    """신고 사유 또는 문의 내용"""

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if self.type == "report" and (self.target_type is None or self.target_id is None):
            raise ValueError("신고에는 대상이 필요합니다.")
        if self.type == "inquiry" and (self.target_type is not None or self.title is None):
            raise ValueError("문의에는 제목이 필요하고 대상은 없습니다.")
        return self


class ReportItem(CamelModel):
    id: str
    type: str
    title: str
    content: str
    target_type: str | None
    status: str
    """처리 상태: pending(접수), resolved(처리), rejected(반려)"""
    reply_content: str | None
    created_at: datetime


class ListReportsQuery(CamelModel):
    limit: int = Field(REPORT_DEFAULT_LIMIT, ge=1, le=REPORT_MAX_LIMIT)
    cursor: str | None = None


class ReportListResponse(CamelModel):
    items: list[ReportItem]
    next_cursor: str | None


class CreateBlockRequest(CamelModel):
    """차단할 회원을 그 회원의 글 또는 댓글로 고른다(둘 중 하나)."""

    post_id: int | None = Field(None, ge=1)
    comment_id: int | None = Field(None, ge=1)

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if (self.post_id is None) == (self.comment_id is None):
            raise ValueError("postId와 commentId 중 하나만 보냅니다.")
        return self


class BlockItem(CamelModel):
    id: int
    nickname: str | None
    """차단할 때가 아니라 지금 닉네임. 없으면 null"""
    created_at: datetime


class BlockListResponse(CamelModel):
    items: list[BlockItem]


class ImageUploadResponse(CamelModel):
    image_key: str
    """글쓰기 요청의 imageKey로 보낸다"""
