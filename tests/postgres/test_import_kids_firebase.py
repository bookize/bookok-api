"""키즈 회원 Firebase 가져오기의 원본 읽기와 시험 실행을 실제 Postgres로 돌려 본다(#53).

원본 DB(`kids_source_schema.sql`)는 이 모듈에서 만들고, 공용 API 탈퇴 목록은 공유 시험 DB
(`pg_urls`)에서 읽는다. Firebase는 부르지 않는다(시험 실행). 값은 모두 가짜.
"""

import asyncio
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from app.core import db
from app.core.config import settings
from jobs.import_kids_firebase.run import main, read_accounts
from jobs.import_kids_firebase.transform import SourceIdentity, plan_import
from tests.postgres.conftest import ADMIN_URL, PgUrls, _admin_exec

pytestmark = pytest.mark.postgres

SCHEMA_SQL = Path(__file__).with_name("kids_source_schema.sql")
HASH = "$2a$10$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ01234"
EMAIL_USER = UUID("00000000-0000-4000-8000-0000000000e1")
KAKAO_USER = UUID("00000000-0000-4000-8000-0000000000e2")
WITHDRAWN = UUID("00000000-0000-4000-8000-0000000000e3")
BANNED = UUID("00000000-0000-4000-8000-0000000000e4")
REQUESTED = UUID("00000000-0000-4000-8000-0000000000e5")
T1 = datetime(2025, 1, 1, tzinfo=UTC)

SEED = [
    (
        "INSERT INTO auth.users (id, email, encrypted_password, created_at, email_confirmed_at,"
        " last_sign_in_at) VALUES (:id, 'mom@example.com', :hash, :t, :t, :t)",
        {"id": EMAIL_USER, "hash": HASH, "t": T1},
    ),
    (
        "INSERT INTO auth.users (id, encrypted_password, created_at) VALUES (:id, '', :t)",
        {"id": KAKAO_USER, "t": T1},
    ),
    ("INSERT INTO auth.users (id, created_at) VALUES (:id, :t)", {"id": WITHDRAWN, "t": T1}),
    (
        "INSERT INTO auth.users (id, email, created_at, banned_until)"
        " VALUES (:id, 'b@example.com', :t, :until)",
        {"id": BANNED, "t": T1, "until": datetime.now(UTC) + timedelta(days=30)},
    ),
    ("INSERT INTO auth.users (id, created_at) VALUES (:id, :t)", {"id": REQUESTED, "t": T1}),
    (
        "INSERT INTO auth.identities (user_id, provider, provider_id, identity_data)"
        " VALUES (:id, 'email', :sid, '{\"email\": \"mom@example.com\"}'),"
        " (:id, 'google', 'g-1', '{\"email\": \"mom@example.com\"}')",
        {"id": EMAIL_USER, "sid": str(EMAIL_USER)},
    ),
    (
        "INSERT INTO auth.identities (user_id, provider, provider_id, identity_data)"
        " VALUES (:id, 'kakao', '1234567', '{}')",
        {"id": KAKAO_USER},
    ),
    (
        "INSERT INTO auth.identities (user_id, provider, provider_id) VALUES"
        " (:w, 'google', 'g-3'), (:b, 'apple', 'a-4'), (:r, 'google', 'g-5')",
        {"w": WITHDRAWN, "b": BANNED, "r": REQUESTED},
    ),
    ("INSERT INTO public.profiles (id, is_active) VALUES (:id, false)", {"id": WITHDRAWN}),
]


def run(coro):
    return asyncio.run(coro)


async def _seed(url: str) -> None:
    engine = db.make_engine(url, poolclass=NullPool)
    async with engine.begin() as conn:
        for stmt in SCHEMA_SQL.read_text().split(";\n"):
            if stmt.strip():
                await conn.execute(text(stmt))
        for sql, params in SEED:
            await conn.execute(text(sql), params)
    await engine.dispose()


@pytest.fixture(scope="module")
def source_url() -> Iterator[str]:
    if not ADMIN_URL:
        pytest.skip("TEST_DATABASE_URL이 없어 Postgres 테스트를 건너뛴다")
    name = f"kids_fb_src_{secrets.token_hex(4)}"
    run(_admin_exec(ADMIN_URL, f"CREATE DATABASE {name}"))
    url = (
        make_url(db.normalize_database_url(ADMIN_URL))
        .set(database=name)
        .render_as_string(hide_password=False)
    )
    run(_seed(url))
    yield url
    run(_admin_exec(ADMIN_URL, f"DROP DATABASE {name} WITH (FORCE)"))


def test_reads_supabase_accounts_with_links(source_url):
    async def read():
        engine = db.make_engine(source_url, poolclass=NullPool)
        async with engine.connect() as conn:
            accounts = await read_accounts(conn)
        await engine.dispose()
        return {a.id: a for a in accounts}

    accounts = run(read())
    mom = accounts[EMAIL_USER]
    assert mom.email == "mom@example.com"
    assert mom.email_confirmed is True
    assert mom.password_hash == HASH
    assert SourceIdentity("google", "g-1", "mom@example.com") in mom.identities
    kakao = accounts[KAKAO_USER]
    assert kakao.email is None
    assert kakao.identities == [SourceIdentity("kakao", "1234567", None)]
    assert accounts[WITHDRAWN].withdrawn is True
    assert accounts[BANNED].banned is True

    plan = plan_import(list(accounts.values()), frozenset({REQUESTED}))
    assert plan.providers == {"password": 1, "google.com": 1, "oidc.kakao": 1, "apple.com": 1}
    assert plan.skipped == {"withdrawn": 1, "deletion_requested": 1}


def test_dry_run_reads_deletion_list_and_prints_counts_only(
    source_url, pg_urls: PgUrls, monkeypatch, capsys
):
    async def queue(sql: str) -> None:
        engine = db.make_engine(pg_urls.owner, poolclass=NullPool)
        async with engine.begin() as conn:
            await conn.execute(text(sql), {"s": str(REQUESTED), "b": BANNED})
        await engine.dispose()

    monkeypatch.setattr(settings, "database_url", pg_urls.owner)
    run(queue("INSERT INTO account_deletion_tasks (target, subject) VALUES ('supabase', :s)"))
    # 탈퇴 유예 중(아직 삭제 목록에 없음)
    run(queue("INSERT INTO users (id, auth_provider, deleted_at) VALUES (:b, 'apple', now())"))
    try:
        assert run(main(source_url, False, None, False)) == 0
    finally:
        run(queue("DELETE FROM account_deletion_tasks WHERE subject = :s"))
        run(queue("DELETE FROM users WHERE id = :b"))

    out = capsys.readouterr().out
    assert "원본 회원\t5" in out
    assert "가져올 회원\t2" in out
    assert "deletion_requested\t2" in out
    assert "oidc.kakao\t1" in out
    assert "시험 실행" in out
    assert "@" not in out
    assert str(EMAIL_USER) not in out
