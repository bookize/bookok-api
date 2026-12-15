"""recommendation_request.selection에 llm_rerank 허용

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        op.f("ck_recommendation_request_selection"),
        "recommendation_request",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_recommendation_request_selection"),
        "recommendation_request",
        "selection in ('embedding', 'llm_rerank', 'loan_order')",
    )


def downgrade() -> None:
    # NOT VALID 제약은 기존 llm_rerank 행에 대한 jobs.purge의 UPDATE(concern=NULL)를 막는다.
    # embedding/loan_order 집계를 오염시키지 않도록 NULL로 정리한 뒤 일반(VALID) 제약을 복원한다.
    # (기존 0권 결과는 result_count=0, 롤백된 llm_rerank 행은 result_count>0으로 구분 가능)
    op.execute("UPDATE recommendation_request SET selection = NULL WHERE selection = 'llm_rerank'")
    op.drop_constraint(
        op.f("ck_recommendation_request_selection"),
        "recommendation_request",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_recommendation_request_selection"),
        "recommendation_request",
        "selection in ('embedding', 'loan_order')",
    )
