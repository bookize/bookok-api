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
    op.drop_constraint(
        op.f("ck_recommendation_request_selection"),
        "recommendation_request",
        type_="check",
    )
    # 이미 쌓인 selection='llm_rerank' 이력을 덮어쓰지 않으면서 롤백이 막히지 않도록
    # NOT VALID로 제약을 추가한다(롤백 이후 새로 들어오는 쓰기부터 옛 제약을 강제).
    op.create_check_constraint(
        op.f("ck_recommendation_request_selection"),
        "recommendation_request",
        "selection in ('embedding', 'loan_order')",
        postgresql_not_valid=True,
    )
