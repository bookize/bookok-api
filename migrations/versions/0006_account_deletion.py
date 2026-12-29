"""탈퇴 삭제 작업: 외부 계정 삭제 목록과 삭제 전용 역할 api_purge (#48, 09 문서 6장)

이 마이그레이션은 더하기만 한다. 기존 테이블의 구조와 데이터는 바꾸지 않는다.
- `account_deletion_tasks`: 회원 행을 지운 뒤 남은 Firebase·Supabase 계정 삭제(재시도 목록)
- `api_purge`(NOLOGIN): 삭제 작업(jobs/delete_accounts.py)만 건다. 회원 행 삭제와 목록 관리만
  할 수 있다. 연관 데이터의 연쇄 삭제는 외래 키가 테이블 주인 권한으로 하므로 따로 주지 않는다
- `api_core`는 목록을 읽기만 한다(남은 계정의 토큰으로 회원을 새로 만들지 않게)
- 앱 로그인 사용자를 `api_purge` 멤버로 넣는 것은 운영 절차로 한다
  (docs/operations.md 'DB 역할 전환')

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 역할은 클러스터 단위라 다른 DB에 이미 있을 수 있다
    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'api_purge') THEN"
        " CREATE ROLE api_purge NOLOGIN; END IF; END $$"
    )

    op.create_table(
        "account_deletion_tasks",
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "target IN ('firebase', 'supabase')", name=op.f("ck_account_deletion_tasks_target")
        ),
        sa.PrimaryKeyConstraint("target", "subject", name=op.f("pk_account_deletion_tasks")),
    )

    op.execute("GRANT USAGE ON SCHEMA public TO api_purge")
    op.execute("GRANT SELECT, DELETE ON public.users TO api_purge")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.account_deletion_tasks TO api_purge")
    op.execute("GRANT SELECT ON public.account_deletion_tasks TO api_core")


def downgrade() -> None:
    op.execute("REVOKE ALL ON public.account_deletion_tasks FROM api_core, api_purge")
    op.execute("REVOKE ALL ON public.users FROM api_purge")
    op.execute("REVOKE USAGE ON SCHEMA public FROM api_purge")
    op.drop_table("account_deletion_tasks")
    # 역할은 클러스터 단위라 다른 DB가 쓰고 있을 수 있어 지우지 않는다(권한만 회수했다)
