"""키즈 전용 테이블(`kids` 스키마, docs/08-shared-db.md). 이 기능(/api/kids/*)만 읽고 쓴다.

DB에서는 `api_kids` 역할만 `kids` 스키마에 권한이 있고, 회원 데이터 행은 RLS로 본인 것만
보인다(마이그레이션 0005, 나머지 키즈 테이블은 0009·0010·0011). 문해력·커뮤니티 모델은
아직 API가 쓰지 않는다(#50에서 옮긴다).

자녀 이름·생년월일 같은 값은 로그에 남기지 않는다.
"""

from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Integer,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import books as _books  # noqa: F401  books 테이블을 metadata에 등록(FK 대상)
from app.core import users as _users  # noqa: F401  users 테이블을 metadata에 등록(FK 대상)
from app.core.db import Base, JsonB, TextArray

AGE_GROUPS = ("영아", "유아", "초등저학년", "초등고학년")


class Child(Base):
    """부모 계정 아래의 자녀 1명. 자녀는 계정이 아니다(#47).

    키즈 `children` 그대로이고, `type`은 `age_group`(0011)이다. 생년월일에서 정하되 부모가 바꿀 수
    있고, 비어 있으면 API가 생년월일로 계산한다.
    """

    __tablename__ = "children"
    __table_args__ = (
        CheckConstraint(
            "age_group IN ('영아', '유아', '초등저학년', '초등고학년')", name="age_group"
        ),
        {"schema": "kids"},
    )

    # 이관 때 기존 id를 그대로 넣고 시퀀스를 최댓값 다음으로 맞춘다(08 문서 2장)
    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True
    )
    parent_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str | None] = mapped_column(Text)
    nickname: Mapped[str | None] = mapped_column(Text)
    birthdate: Mapped[date | None] = mapped_column(Date)
    gender: Mapped[str | None] = mapped_column(Text)
    preferred_topics: Mapped[list[str] | None] = mapped_column(TextArray)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    age_group: Mapped[str | None] = mapped_column(Text)


# 아래는 마이그레이션 0009·0010의 테이블이다. 독서 기록·목표·법정대리인 동의·서평은 키즈 API(#50)가
# 쓰고, 문해력·커뮤니티는 아직 쓰지 않는다.
# 제약 이름은 마이그레이션과 같아야 한다(test_migration_constraint_names_match_models).
# 인덱스와 Postgres 전용 CHECK는 마이그레이션이 기준이고, 테스트용 SQLite에서는 만들지 않는다.

_PG = "postgresql"


def _user_fk() -> ForeignKey:
    return ForeignKey("users.id", ondelete="CASCADE")


def _child_fk() -> ForeignKey:
    return ForeignKey("kids.children.id", ondelete="CASCADE")


def _created_at(*, nullable: bool = False) -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=nullable)


class ReadBook(Base):
    """키즈 앱의 자녀 독서 기록(결정 1). 원본과 같이 자녀가 반드시 있다.

    `book_id`가 없으면 직접 입력 챌린지다. 성인 `reading_records`와 합치지 않는다.
    """

    __tablename__ = "read_books"
    __table_args__ = (
        CheckConstraint(
            "difficulty_rating IN ('쉬움', '적당', '어려움')", name="difficulty_rating"
        ),
        CheckConstraint("rating BETWEEN 1 AND 5", name="rating"),
        CheckConstraint("reading_time_minutes >= 0", name="reading_time_minutes"),
        UniqueConstraint("child_id", "book_id"),  # 한 자녀가 같은 책을 두 번 기록하지 않는다
        {"schema": "kids"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)
    child_id: Mapped[int] = mapped_column(BigInteger, _child_fk(), nullable=False)
    # NO ACTION: 탈퇴 삭제로 기록과 직접 입력 도서가 함께 지워져도 오류가 없다
    book_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("books.id"))
    read_date: Mapped[datetime] = _created_at()  # 기본값은 기록한 시각
    created_at: Mapped[datetime] = _created_at()
    observation_data: Mapped[Any] = mapped_column(
        JsonB, nullable=True
    )  # 마이그레이션과 같게 null 허용
    rating: Mapped[int | None] = mapped_column(Integer)
    difficulty_rating: Mapped[str | None] = mapped_column(Text)
    reading_time_minutes: Mapped[int | None] = mapped_column(Integer)


class KidsReadingGoal(Base):
    """키즈 앱의 독서 목표(기간·권수). 성인 연간 목표와 구조가 달라 따로 둔다."""

    __tablename__ = "reading_goals"
    __table_args__ = (
        CheckConstraint("goal_type IN ('weekly', 'monthly')", name="goal_type"),
        CheckConstraint("target_books > 0", name="target_books"),
        CheckConstraint("end_date >= start_date", name="date_range"),
        {"schema": "kids"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)
    child_id: Mapped[int] = mapped_column(BigInteger, _child_fk(), nullable=False)
    goal_type: Mapped[str] = mapped_column(Text, nullable=False)
    target_books: Mapped[int] = mapped_column(Integer, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    is_active: Mapped[bool | None] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime | None] = _created_at(nullable=True)
    updated_at: Mapped[datetime | None] = _created_at(nullable=True)


class LiteracyPassage(Base):
    """문해력 지문(자체 제작). 임베딩은 저장하지 않는다(결정 4)."""

    __tablename__ = "literacy_passages"
    __table_args__ = (
        CheckConstraint("grade_level BETWEEN 0 AND 6", name="grade_level"),
        {"schema": "kids"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    grade_level: Mapped[int] = mapped_column(Integer, nullable=False)  # 0: 유아, 1~6: 초등 학년
    genre: Mapped[str] = mapped_column(Text, nullable=False)
    interest_tags: Mapped[list[str] | None] = mapped_column(TextArray)
    word_count: Mapped[int] = mapped_column(Integer, nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False)
    source_attribution: Mapped[str | None] = mapped_column(Text)
    key_vocabularies: Mapped[Any] = mapped_column(
        JsonB, nullable=True
    )  # 마이그레이션과 같게 null 허용
    is_active: Mapped[bool | None] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime | None] = _created_at(nullable=True)


class LiteracyQuestion(Base):
    """지문 문항과 낱말 문항(`passage_id` 없음). 정답은 API가 클라이언트에 보내지 않는다."""

    __tablename__ = "literacy_questions"
    __table_args__ = (
        CheckConstraint(
            "area IN ('vocabulary', 'factual', 'inferential', 'critical')", name="area"
        ),
        CheckConstraint("correct_answer BETWEEN 0 AND 3", name="correct_answer"),
        CheckConstraint(
            "jsonb_typeof(options) = 'array' AND jsonb_array_length(options) = 4",
            name="options_len",
        ).ddl_if(dialect=_PG),
        CheckConstraint("item_order BETWEEN 0 AND 19", name="item_order_range"),
        CheckConstraint(
            "(question_type = 'passage' AND passage_id IS NOT NULL AND evidence IS NOT NULL)"
            " OR (question_type IN ('cloze', 'synonym', 'antonym', 'meaning', 'spelling',"
            " 'odd_one_out') AND passage_id IS NULL AND area = 'vocabulary'"
            " AND grade_level IS NOT NULL AND grade_level BETWEEN 0 AND 6)",
            name="type_shape",
        ),
        {"schema": "kids"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    passage_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("kids.literacy_passages.id", ondelete="CASCADE")
    )
    area: Mapped[str] = mapped_column(Text, nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[Any] = mapped_column(JsonB, nullable=False)
    correct_answer: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence: Mapped[str | None] = mapped_column(Text)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    critic_score: Mapped[int | None] = mapped_column(Integer, server_default="100")
    is_verified: Mapped[bool | None] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime | None] = _created_at(nullable=True)
    item_order: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    review_note: Mapped[str | None] = mapped_column(Text)
    question_type: Mapped[str] = mapped_column(Text, nullable=False, server_default="passage")
    grade_level: Mapped[int | None] = mapped_column(SmallInteger)


class LiteracyAssessment(Base):
    """자녀 문해력 진단 결과. 처방 도서는 ISBN만 둔다(도서 스냅샷 저장 금지)."""

    __tablename__ = "literacy_assessments"
    __table_args__ = (
        CheckConstraint("grade_level BETWEEN 0 AND 6", name="grade_range"),
        CheckConstraint(
            "score_vocabulary BETWEEN 0 AND 100 AND score_factual BETWEEN 0 AND 100"
            " AND score_inferential BETWEEN 0 AND 100 AND score_critical BETWEEN 0 AND 100"
            " AND (score_fluency IS NULL OR score_fluency BETWEEN 0 AND 100)"
            " AND total_bli_score BETWEEN 0 AND 100",
            name="score_range",
        ),
        {"schema": "kids"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)
    child_id: Mapped[int] = mapped_column(BigInteger, _child_fk(), nullable=False)
    passage_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("kids.literacy_passages.id", ondelete="RESTRICT"), nullable=False
    )
    grade_level: Mapped[int] = mapped_column(Integer, nullable=False)
    reading_time_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_wpm: Mapped[float] = mapped_column(Numeric(6, 2, asdecimal=False), nullable=False)
    effective_wpm: Mapped[float] = mapped_column(Numeric(6, 2, asdecimal=False), nullable=False)
    answers: Mapped[Any] = mapped_column(JsonB, nullable=False)
    score_vocabulary: Mapped[int] = mapped_column(Integer, nullable=False)
    score_factual: Mapped[int] = mapped_column(Integer, nullable=False)
    score_inferential: Mapped[int] = mapped_column(Integer, nullable=False)
    score_critical: Mapped[int] = mapped_column(Integer, nullable=False)
    score_fluency: Mapped[int | None] = mapped_column(Integer)  # 유창성 미산정 허용
    total_bli_score: Mapped[int] = mapped_column(Integer, nullable=False)
    bli_tier: Mapped[str] = mapped_column(Text, nullable=False)
    weakest_area: Mapped[str] = mapped_column(Text, nullable=False)
    strength_area: Mapped[str] = mapped_column(Text, nullable=False)
    ai_diagnosis_summary: Mapped[str] = mapped_column(Text, nullable=False)  # 아동 평가 문장
    prescribed_keywords: Mapped[list[str] | None] = mapped_column(TextArray)
    prescribed_isbns: Mapped[list[str] | None] = mapped_column(TextArray)
    created_at: Mapped[datetime | None] = _created_at(nullable=True)
    scoring_version: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    passage_snapshot: Mapped[Any] = mapped_column(
        JsonB, nullable=True
    )  # 마이그레이션과 같게 null 허용
    session_nonce: Mapped[UUID | None] = mapped_column(Uuid)


class LiteracyItemResponse(Base):
    """문항 정답률 통계. 진단이 지워져도 익명으로 남는다(`assessment_id` SET NULL)."""

    __tablename__ = "literacy_item_responses"
    __table_args__ = (
        CheckConstraint("grade_level BETWEEN 0 AND 6", name="grade_level"),
        CheckConstraint("selected BETWEEN -1 AND 3", name="selected"),
        CheckConstraint("correct_answer BETWEEN 0 AND 3", name="correct_answer"),
        CheckConstraint("total_score BETWEEN 0 AND 100", name="total_score"),
        UniqueConstraint("session_nonce", "question_id"),
        {"schema": "kids"},
    )

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), Identity(always=True), primary_key=True
    )
    session_nonce: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    assessment_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("kids.literacy_assessments.id", ondelete="SET NULL")
    )
    question_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("kids.literacy_questions.id", ondelete="CASCADE"), nullable=False
    )
    passage_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("kids.literacy_passages.id", ondelete="SET NULL")
    )
    grade_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    area: Mapped[str] = mapped_column(Text, nullable=False)
    question_type: Mapped[str] = mapped_column(Text, nullable=False, server_default="passage")
    selected: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # -1: 모르겠어요
    correct_answer: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    is_correct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    unsure: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    time_spent_sec: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    total_score: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = _created_at()


class LiteracyWordAnswer(Base):
    """낱말 문항 응답. 세션(nonce)당 문항별 첫 답만 인정한다."""

    __tablename__ = "literacy_word_answers"
    __table_args__ = (
        CheckConstraint("selected BETWEEN 0 AND 3", name="selected"),
        {"schema": "kids"},
    )

    nonce: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    question_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("kids.literacy_questions.id", ondelete="CASCADE"), primary_key=True
    )
    selected: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = _created_at()


class GuardianConsent(Base):
    """자녀를 추가할 때 법정대리인 동의 한 행. 고치거나 지우지 않는다(탈퇴 땐 연쇄 삭제, B-4)."""

    __tablename__ = "guardian_consents"
    __table_args__ = {"schema": "kids"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True
    )
    child_id: Mapped[int] = mapped_column(BigInteger, _child_fk(), nullable=False)
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)
    version: Mapped[str] = mapped_column(Text, nullable=False)
    agreed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Post(Base):
    """커뮤니티 게시글(구조만, 0010)."""

    __tablename__ = "posts"
    __table_args__ = {"schema": "kids"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True
    )
    created_at: Mapped[datetime] = _created_at()
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    author_nickname: Mapped[str] = mapped_column(Text, nullable=False)
    views: Mapped[int | None] = mapped_column(Integer, server_default="0")
    image_url: Mapped[str | None] = mapped_column(Text)
    is_notice: Mapped[bool | None] = mapped_column(Boolean, server_default="false")
    is_deleted: Mapped[bool | None] = mapped_column(Boolean, server_default="false")
    likes: Mapped[int | None] = mapped_column(Integer, server_default="0")
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)


class Comment(Base):
    """커뮤니티 댓글과 대댓글(`parent_id`, 구조만)."""

    __tablename__ = "comments"
    __table_args__ = {"schema": "kids"}  # noqa: RUF012

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True
    )
    post_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("kids.posts.id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)
    author_nickname: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    parent_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("kids.comments.id", ondelete="CASCADE")
    )
    is_secret: Mapped[bool | None] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = _created_at()
    is_deleted: Mapped[bool | None] = mapped_column(Boolean, server_default="false")


class Report(Base):
    """신고·문의(구조만)."""

    __tablename__ = "reports"
    __table_args__ = (
        CheckConstraint("type IN ('report', 'inquiry')", name="type"),
        CheckConstraint("target_type IN ('post', 'comment', 'book', 'other')", name="target_type"),
        CheckConstraint("status IN ('pending', 'resolved', 'rejected')", name="status"),
        {"schema": "kids"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    target_type: Mapped[str | None] = mapped_column(Text)
    target_id: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    reply_content: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()


class Review(Base):
    """도서 서평. 책별로 모두에게 공개, 회원당 같은 책에 한 편(0011).

    쓰기에는 직접 입력 도서 소유 검사(RLS)가 걸린다.
    """

    __tablename__ = "reviews"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 5", name="rating"),
        UniqueConstraint("user_id", "book_id"),
        {"schema": "kids"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    book_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("books.id"))
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)
    rating: Mapped[int | None] = mapped_column(Integer)
    review_text: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class PostLike(Base):
    """게시글 좋아요. 회원당 한 번, 좋아요 수는 이 표의 건수다(0013)."""

    __tablename__ = "post_likes"
    __table_args__ = {"schema": "kids"}  # noqa: RUF012

    post_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("kids.posts.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), primary_key=True)
    created_at: Mapped[datetime] = _created_at()


class PostView(Base):
    """게시글 조회. 회원당 한 번 세고, 조회수는 이 표의 건수다(0013)."""

    __tablename__ = "post_views"
    __table_args__ = {"schema": "kids"}  # noqa: RUF012

    post_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("kids.posts.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), primary_key=True)
    created_at: Mapped[datetime] = _created_at()


class UserBlock(Base):
    """내가 차단한 회원. 커뮤니티 목록에서 그 회원의 글·댓글을 뺀다(0013)."""

    __tablename__ = "user_blocks"
    __table_args__ = (
        CheckConstraint("user_id <> blocked_user_id", name="not_self"),
        UniqueConstraint("user_id", "blocked_user_id"),
        {"schema": "kids"},
    )

    # 차단 해제에 쓰는 id. 앱에 상대 회원 id를 내보내지 않는다
    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True
    )
    user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)
    blocked_user_id: Mapped[UUID] = mapped_column(Uuid, _user_fk(), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class Popup(Base):
    """앱 첫 화면 팝업(옛 Supabase `popups`, 0013). `api_kids`는 읽기만 한다."""

    __tablename__ = "popups"
    __table_args__ = {"schema": "kids"}  # noqa: RUF012

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str | None] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text)
    link_url: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
