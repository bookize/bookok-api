"""성인 독서 기록과 연간 목표(docs/design.md '도서·키즈 데이터', 이슈 #56).

기록(`records`), 통계(`stats`), AI 사서(`librarian`) 기능이 함께 읽으므로 `bookok/models.py`에 둔다.
키즈의 독서 기록(`kids.read_books`)과는 합치지 않는다(쟁점 A-1). 성인 기능은 이 테이블만 쓴다.
책 정보는 `book_id`(공통 `books`)로만 잇고, 예스24 제목·표지 등은 저장하지 않는다(약관).
회원 id와 기록 내용은 로그에 남기지 않는다.
"""

from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import books as _books  # noqa: F401  books·categories 테이블을 metadata에 등록(FK 대상)
from app.core.db import Base

REVIEW_MAX_LENGTH = 2000  # app/modules/bookok/records/schemas.py의 REVIEW_MAX_LENGTH와 같다


class ReadingRecord(Base):
    """회원이 읽은 책 1건. 같은 책을 같은 날 두 번 기록할 수 없다(재독은 다른 날짜)."""

    __tablename__ = "reading_records"
    __table_args__ = (
        # 0.5~5.0, 0.5 단위. 부동소수 비교를 피하려고 numeric(2,1)에 건다(SQLite에는 floor가 없다)
        CheckConstraint(
            "rating BETWEEN 0.5 AND 5.0 AND rating * 2 = floor(rating * 2)", name="rating"
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(f"length(review) <= {REVIEW_MAX_LENGTH}", name="review"),
        UniqueConstraint("user_id", "book_id", "read_date"),
        # 목록의 주 접근 경로: 내 기록을 (read_date DESC, id DESC) 키셋 페이지네이션으로
        Index(
            "ix_reading_records_user_date",
            "user_id",
            text("read_date DESC"),
            text("id DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"))
    # NO ACTION: 탈퇴 한 번에 기록과 직접 입력 도서가 함께 지워져도 문장 끝에 검사한다
    book_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("books.id"), index=True)
    read_date: Mapped[date] = mapped_column(Date)  # KST 달력 날짜. 미래 날짜 금지는 API가 검증한다
    # float으로 받는다(통계 계산과 API 스키마가 float). 값은 0.5 단위라 numeric(2,1)에서 정확하다
    rating: Mapped[float] = mapped_column(Numeric(2, 1, asdecimal=False))
    review: Mapped[str | None] = mapped_column(Text)
    # 이 기록만 책의 기본 카테고리 대신 쓸 카테고리. null이면 책의 category_code를 따른다
    category_override: Mapped[str | None] = mapped_column(Text, ForeignKey("categories.code"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ReadingGoal(Base):
    """회원의 연간 목표 권수(연도마다 1건)."""

    __tablename__ = "reading_goals"
    __table_args__ = (
        CheckConstraint("year BETWEEN 1900 AND 2100", name="year"),
        CheckConstraint("target_count BETWEEN 1 AND 1000", name="target_count"),
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    year: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    target_count: Mapped[int] = mapped_column(Integer)
