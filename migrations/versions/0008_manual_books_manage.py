"""직접 입력 도서 수정·삭제 권한과 RLS 정책 (#72, docs/08-shared-db.md 2장)

`api_core`가 직접 입력 도서(`created_by`가 있는 행)를 고치고 지울 수 있게 한다. 더하기만 한다.
- 수정은 `title`·`authors`·`category_code` 세 컬럼만 허용한다(컬럼 권한). `isbn13`·`created_by`는
  바꿀 수 없어서, 직접 입력 도서가 ISBN 도서로 바뀌거나 다른 회원에게 넘어가는 일을 권한 단계에서
  막는다.
- 정책은 "내가 만든 도서"(`created_by = 나`)만 허용한다. ISBN 도서(`created_by`가 null)는 비교가
  참이 되지 않아 수정·삭제할 수 없다. 키즈 라우터(`api_kids`)는 이 권한이 없어 영향이 없다.
- 도서를 참조하는 `reading_records`·`book_scraps`의 외래 키는 NO ACTION이라 기록이나 찜이 있는
  도서를 지우면 DB 오류가 난다. API는 먼저 확인해 409로 알리고, 이 오류는 마지막 방어선이다.
- 기존 정책(`visible_books`, `insert_books`)과 `books`의 다른 권한은 바꾸지 않는다.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-14
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0005와 같은 식. 마이그레이션은 서로 import하지 않고 그 시점의 식을 고정한다.
APP_USER = "(SELECT nullif(current_setting('app.user_id', true), '')::uuid)"


def upgrade() -> None:
    # 컬럼 권한은 테이블 권한과 한 문장에 섞을 수 없어 나눠서 준다
    op.execute("GRANT UPDATE (title, authors, category_code) ON public.books TO api_core")
    op.execute("GRANT DELETE ON public.books TO api_core")
    op.execute(
        "CREATE POLICY update_own_manual_books ON public.books FOR UPDATE"
        f" USING (created_by = {APP_USER}) WITH CHECK (created_by = {APP_USER})"
    )
    op.execute(
        "CREATE POLICY delete_own_manual_books ON public.books FOR DELETE"
        f" USING (created_by = {APP_USER})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY delete_own_manual_books ON public.books")
    op.execute("DROP POLICY update_own_manual_books ON public.books")
    op.execute("REVOKE DELETE ON public.books FROM api_core")
    op.execute("REVOKE UPDATE (title, authors, category_code) ON public.books FROM api_core")
