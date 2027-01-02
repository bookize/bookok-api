"""피드백·클릭·프로필 테이블.

추천 책 행(recommendation_item)은 recommendations 기능의 테이블이다. 기능끼리 import하지
않으므로 여기서는 테이블 이름 문자열로만 FK를 건다(Alembic·테스트에서는 두 기능의 모델이
같은 Base.metadata에 등록돼 있어야 한다).

익명 집계가 원칙이라 IP·사용자 식별자 컬럼은 두지 않는다(test_engagement가 컬럼 목록을 고정한다).
예외는 프로필의 이메일 하나다. 사용자가 앱 출시 안내를 받겠다고 직접 적은 값만 저장하고,
안내를 보낸 뒤 jobs/purge_emails.py로 한꺼번에 지운다.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.web.db import WebBase


class RecommendationFeedback(WebBase):
    """책 1권에 대한 피드백. 책당 1회라 (request_id, isbn)이 PK다. 수정·취소 없음."""

    __tablename__ = "recommendation_feedback"
    __table_args__ = (
        ForeignKeyConstraint(
            ["request_id", "isbn"],
            ["recommendation_item.request_id", "recommendation_item.isbn"],
            ondelete="CASCADE",
        ),
        CheckConstraint("vote in ('like', 'already_read', 'dislike')", name="vote"),
    )

    request_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    isbn: Mapped[str] = mapped_column(Text, primary_key=True)
    vote: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RecommendationClick(WebBase):
    """링크 클릭 1회. 같은 책을 여러 번 눌러도 누를 때마다 1행이다."""

    __tablename__ = "recommendation_click"
    __table_args__ = (
        ForeignKeyConstraint(
            ["request_id", "isbn"],
            ["recommendation_item.request_id", "recommendation_item.isbn"],
            ondelete="CASCADE",
        ),
        CheckConstraint("target in ('buy')", name="target"),
    )

    click_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    isbn: Mapped[str] = mapped_column(Text, nullable=False)
    target: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RecommendationProfile(WebBase):
    """결과를 보기 전에 받는 성별·연령대(필수)와 앱 출시 안내용 이메일(선택). 추천당 1회."""

    __tablename__ = "recommendation_profile"
    __table_args__ = (
        CheckConstraint("gender in ('female', 'male', 'none')", name="gender"),
        # "8"(초등)은 이제 받지 않지만 예전 행이 있어 제약에는 남긴다(#130)
        CheckConstraint("age_group in ('8', '14', '20', '30', '40', '50', '60')", name="age_group"),
    )

    request_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("recommendation_request.request_id", ondelete="CASCADE"),
        primary_key=True,
    )
    gender: Mapped[str] = mapped_column(Text, nullable=False)
    age_group: Mapped[str] = mapped_column(Text, nullable=False)  # 정보나루 연령 코드
    email: Mapped[str | None] = mapped_column(Text)  # 앱 출시 안내 후 jobs/purge_emails.py로 null
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
