"""키즈 전용 테이블(`kids` 스키마, docs/08-shared-db.md). 이 기능(/api/kids/*)만 읽고 쓴다.

DB에서는 `api_kids` 역할만 `kids` 스키마에 권한이 있고, 회원 데이터 행은 RLS로 본인 것만
보인다(마이그레이션 0005). 나머지 키즈 테이블(독서 기록, 문해력, 커뮤니티)은 #52 이관 준비와
함께 추가한다.

자녀 이름·생년월일 같은 값은 로그에 남기지 않는다.
"""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Integer, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core import users as _users  # noqa: F401  users 테이블을 metadata에 등록(FK 대상)
from app.core.db import Base, TextArray


class Child(Base):
    """부모 계정 아래의 자녀 1명. 자녀는 계정이 아니다(#47).

    키즈 `children` 그대로이고, `birthdate`에서 계산되는 `type`만 뺐다.
    """

    __tablename__ = "children"
    __table_args__ = {"schema": "kids"}  # noqa: RUF012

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
