"""공통 도서 테이블: 표준 카테고리, 최소 도서 마스터, 찜(docs/08-shared-db.md 1·2장).

성인 앱(#56)과 키즈(#50) 기능이 함께 쓰므로 core에 둔다.
예스24 제목·소개·목차·표지와 임베딩은 약관상 저장하지 않는다. ISBN 도서는 ISBN과 카테고리만,
직접 입력 도서(isbn13 null)만 제목·저자를 갖는다. 이 규칙은 CHECK 제약이 강제한다.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import users as _users  # noqa: F401  users 테이블을 metadata에 등록(FK 대상)
from app.core.db import Base, TextArray

# 성인 앱 0001_init.sql과 같은 15개(코드, 이름). 마이그레이션 0004가 이 값으로 시드한다
CATEGORIES: tuple[tuple[str, str], ...] = (
    ("NOVEL", "소설"),
    ("POEM_ESSAY", "시·에세이"),
    ("HUMANITIES", "인문"),
    ("SOCIETY", "사회·정치"),
    ("ECON_BIZ", "경제·경영"),
    ("SELF_DEV", "자기계발"),
    ("SCIENCE", "과학"),
    ("HISTORY", "역사"),
    ("ART", "예술·대중문화"),
    ("IT", "IT·컴퓨터"),
    ("TRAVEL_HOBBY", "여행·취미·건강"),
    ("RELIGION", "종교"),
    ("COMICS", "만화"),
    ("CHILD_YA", "어린이·청소년"),
    ("ETC", "기타"),
)


class Category(Base):
    __tablename__ = "categories"

    code: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)


class Book(Base):
    """ISBN 도서(주인 없음, 공유) 또는 직접 입력 도서(만든 회원만 참조)."""

    __tablename__ = "books"
    __table_args__ = (
        # ISBN 도서는 주인이 없고, 직접 입력 도서는 반드시 주인이 있다(탈퇴 때 함께 삭제)
        CheckConstraint("(isbn13 IS NULL) = (created_by IS NOT NULL)", name="owner"),
        # 제목·저자는 직접 입력 도서만. ISBN 도서에 외부 도서 정보를 저장하지 않는다(약관)
        CheckConstraint(
            "(isbn13 IS NULL AND title IS NOT NULL)"
            " OR (isbn13 IS NOT NULL AND title IS NULL AND authors IS NULL)",
            name="manual_fields",
        ),
        CheckConstraint("length(title) BETWEEN 1 AND 300", name="title"),
        CheckConstraint(r"isbn13 ~ '^\d{13}$'", name="isbn13").ddl_if(dialect="postgresql"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    isbn13: Mapped[str | None] = mapped_column(Text, unique=True)
    category_code: Mapped[str] = mapped_column(
        Text, ForeignKey("categories.code"), nullable=False, server_default="ETC"
    )
    title: Mapped[str | None] = mapped_column(Text)
    authors: Mapped[list[str] | None] = mapped_column(TextArray)
    created_by: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BookScrap(Base):
    """회원의 찜 1건. 위치(public/kids)는 08-shared-db.md 쟁점 A-3."""

    __tablename__ = "book_scraps"

    user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # NO ACTION: 탈퇴 한 번에 기록과 직접 입력 도서가 함께 지워져도 문장 끝에 검사한다
    book_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("books.id"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
