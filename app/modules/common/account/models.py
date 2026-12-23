"""약관·개인정보 동의 이력(docs/08-shared-db.md `user_consents`, #47 약관 추천안).

동의할 때마다 1행을 쌓는다(덮어쓰지 않음). 약관 버전이 바뀌면 새 버전으로 다시 동의한 행이 생긴다.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import users as _users  # noqa: F401  users 테이블을 metadata에 등록(FK 대상)
from app.core.db import Base

CONSENT_TYPES = (
    "terms",
    "privacy",
    "age14",
    "marketing",
    "concern_ai",
    "kids_terms",
    "kids_community",
)
APPS = ("kids", "adult", "web")


class UserConsent(Base):
    __tablename__ = "user_consents"
    __table_args__ = (
        CheckConstraint(
            "consent_type in (" + ", ".join(f"'{t}'" for t in CONSENT_TYPES) + ")",
            name="consent_type",
        ),
        CheckConstraint("app in (" + ", ".join(f"'{a}'" for a in APPS) + ")", name="app"),
        Index(None, "user_id", "consent_type"),
    )

    # Postgres는 bigint identity, SQLite 테스트는 INTEGER PRIMARY KEY(자동 증가)
    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    consent_type: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[str] = mapped_column(Text, nullable=False)
    app: Mapped[str] = mapped_column(Text, nullable=False)  # 동의한 앱
    agreed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
