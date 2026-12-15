"""추천 결과 저장 테이블 (BE-2). 컬럼은 docs/02-design.md > 데이터 모델.

저장하는 것은 고민과 고른 책의 ISBN·순위·점수·이유뿐이다.
예스24 데이터(제목·저자·소개·목차·표지·링크)와 임베딩 벡터는 약관상 저장하지 않으므로
이 모델에 그런 컬럼을 추가하지 않는다(test_repository가 컬럼 목록을 고정해 확인한다).

피드백·클릭 테이블은 features/engagement 담당이다. 거기서 recommendation_item을
테이블 이름으로만 FK 연결한다.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.web.db import WebBase

# Postgres에서는 text[]. 로컬 테스트용 SQLite에는 배열이 없어 JSON으로 대신한다.
TextArray = ARRAY(Text).with_variant(JSON(), "sqlite")


class RecommendationRequest(WebBase):
    """추천 요청 1건."""

    __tablename__ = "recommendation_request"
    __table_args__ = (
        CheckConstraint(
            # embedding·loan_order는 예전 행에만 있다(고민만 받기 전, 0004)
            "selection in ('embedding', 'llm_rerank', 'loan_order', 'search_order')",
            name="selection",
        ),
    )

    request_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # 고민만 받게 되면서(0004) 새 행은 null. 예전 요청 조건을 보존하려고 컬럼은 남긴다.
    age_group: Mapped[str | None] = mapped_column(Text)
    kdc: Mapped[list[str] | None] = mapped_column(TextArray)
    page_range: Mapped[str | None] = mapped_column(Text)
    concern: Mapped[str | None] = mapped_column(Text)  # 90일 후 null(jobs/purge.py)
    selection: Mapped[str | None] = mapped_column(Text)  # 0권이면 null
    embedding_model: Mapped[str | None] = mapped_column(Text)
    llm_model: Mapped[str | None] = mapped_column(Text)
    result_count: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    degraded: Mapped[list[str]] = mapped_column(TextArray, nullable=False)


class RecommendationItem(WebBase):
    """사용자에게 보여준 책 1권. 책 정보 자체는 저장하지 않고 ISBN만 남긴다."""

    __tablename__ = "recommendation_item"
    __table_args__ = (
        UniqueConstraint("request_id", "isbn"),
        CheckConstraint("reason_type in ('llm', 'template')", name="reason_type"),
    )

    request_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("recommendation_request.request_id", ondelete="CASCADE"), primary_key=True
    )
    rank: Mapped[int] = mapped_column(Integer, primary_key=True)  # 1부터
    isbn: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[float | None] = mapped_column(Float)  # 적합도, 검색순 대체면 null
    reason: Mapped[str | None] = mapped_column(Text)  # LLM 이유는 90일 후 null
    reason_type: Mapped[str] = mapped_column(Text, nullable=False)
