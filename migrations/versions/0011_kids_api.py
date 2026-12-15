"""키즈 API(#50): 자녀 연령 구분 컬럼, 서평 권한·RLS·회원당 한 편 (docs/08-shared-db.md)

이 마이그레이션은 더하기만 한다. 지금 서버는 테이블 주인으로 접속하고 키즈 API는 기본 꺼짐이라
동작이 바뀌지 않는다.
- `kids.children.age_group`: 키즈 앱의 `type`(영아·유아·초등저학년·초등고학년). 생년월일에서 정하되
  부모가 바꿀 수 있다(#50 결정 2026-12-15). 비어 있으면 API가 생년월일로 계산한다
- `kids.reviews`: 책별로 모든 회원에게 공개(키즈 앱과 같음), 쓰기는 본인 이름으로만, 직접 입력 도서
  소유 검사(`OWN_BOOK`). 회원당 같은 책에 한 편(#50 결정). 0010이 구조만 만들어 행이 없다

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0005·0009와 같은 식. 마이그레이션은 서로 import하지 않고 그 시점의 식을 고정한다.
APP_USER = "(SELECT nullif(current_setting('app.user_id', true), '')::uuid)"
OWN_BOOK = (
    "(book_id IS NULL OR EXISTS (SELECT 1 FROM public.books b"
    " WHERE b.id = book_id AND (b.created_by IS NULL OR b.created_by = user_id)))"
)
AGE_GROUPS = "('영아', '유아', '초등저학년', '초등고학년')"


def upgrade() -> None:
    op.add_column("children", sa.Column("age_group", sa.Text(), nullable=True), schema="kids")
    op.create_check_constraint(
        op.f("ck_children_age_group"), "children", f"age_group IN {AGE_GROUPS}", schema="kids"
    )

    op.create_unique_constraint(
        op.f("uq_reviews_user_id_book_id"), "reviews", ["user_id", "book_id"], schema="kids"
    )
    op.execute("GRANT SELECT, INSERT ON kids.reviews TO api_kids")
    op.execute("ALTER TABLE kids.reviews ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY public_read ON kids.reviews FOR SELECT USING (true)")
    op.execute(
        "CREATE POLICY insert_own ON kids.reviews FOR INSERT"
        f" WITH CHECK (user_id = {APP_USER} AND {OWN_BOOK})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY insert_own ON kids.reviews")
    op.execute("DROP POLICY public_read ON kids.reviews")
    op.execute("ALTER TABLE kids.reviews DISABLE ROW LEVEL SECURITY")
    op.execute("REVOKE SELECT, INSERT ON kids.reviews FROM api_kids")
    op.drop_constraint(op.f("uq_reviews_user_id_book_id"), "reviews", schema="kids")
    op.drop_constraint(op.f("ck_children_age_group"), "children", schema="kids")
    op.drop_column("children", "age_group", schema="kids")
