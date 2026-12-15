"""전환기 키즈 연결(app/modules/kids/supabase.py)이 Supabase의 RLS를 그대로 받는지 확인한다.

실제 Supabase에는 연결하지 않는다. 테스트 Postgres에 Supabase와 같은 모양을 만든다.
- `authenticated` 역할, `auth.uid()` 함수(두 가지 정의), RLS가 걸린 `public.children`
- 앱 로그인 역할은 `authenticated`의 멤버이고 자기 권한은 없다
  (Supabase의 postgres 사용자처럼 역할을 바꿔 쓴다)
kids_transaction이 거는 설정만으로 본인 자녀만 보이고 고쳐지는지 본다. 데이터는 가짜 값만 쓴다.
"""

import asyncio
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from sqlalchemy.pool import NullPool

from app.core import db
from app.core.config import settings
from app.modules.kids import supabase
from app.modules.kids.children import service
from app.modules.kids.children.schemas import UpdateChildRequest

pytestmark = pytest.mark.postgres

# supabase/postgres init-scripts의 정의와, request.jwt.claims(JSON)를 읽는 이후 방식
AUTH_UID_DEFINITIONS = {
    "claim_sub": "select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid",
    "claims_json": (
        "select (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub')::uuid"
    ),
}


async def _exec(engine: AsyncEngine, *statements: str, **params: Any) -> None:
    async with engine.begin() as conn:
        for stmt in statements:
            await conn.execute(text(stmt), params)


@pytest.fixture
def supabase_like(pg_urls, owner_engine, monkeypatch) -> Iterator[tuple[UUID, UUID]]:
    """Supabase 모양의 children과 부모 두 명의 자녀. 키즈 연결이 앱 로그인 역할로 붙게 한다."""
    app_role = make_url(pg_urls.app).username
    a, b = uuid4(), uuid4()
    asyncio.run(
        _exec(
            owner_engine,
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated')"
            " THEN CREATE ROLE authenticated NOLOGIN; END IF; END $$",
            f"GRANT authenticated TO {app_role}",
            "CREATE SCHEMA IF NOT EXISTS auth",
            "GRANT USAGE ON SCHEMA auth TO authenticated",
            "CREATE OR REPLACE FUNCTION auth.uid() RETURNS uuid AS $$"
            f" {AUTH_UID_DEFINITIONS['claim_sub']} $$ LANGUAGE sql STABLE",
            "DROP TABLE IF EXISTS public.children",
            "CREATE TABLE public.children (id bigint PRIMARY KEY, parent_id uuid NOT NULL,"
            " name text, nickname text, birthdate date, gender text, preferred_topics text[],"
            " created_at timestamptz DEFAULT now(), type text)",
            "ALTER TABLE public.children ENABLE ROW LEVEL SECURITY",
            "CREATE POLICY own ON public.children USING (parent_id = auth.uid())"
            " WITH CHECK (parent_id = auth.uid())",
            "GRANT SELECT, UPDATE ON public.children TO authenticated",
        )
    )
    asyncio.run(
        _exec(
            owner_engine,
            "INSERT INTO public.children (id, parent_id, nickname) VALUES"
            " (1, :a, 'a1'), (2, :a, 'a2'), (3, :b, 'b1')",
            a=a,
            b=b,
        )
    )
    engine = db.make_engine(pg_urls.app, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(supabase, "get_kids_sessionmaker", lambda: maker)
    monkeypatch.setattr(settings, "kids_supabase_enabled", True)
    yield a, b
    asyncio.run(engine.dispose())


def _define_auth_uid(owner_engine: AsyncEngine, body: str) -> None:
    asyncio.run(
        _exec(
            owner_engine,
            f"CREATE OR REPLACE FUNCTION auth.uid() RETURNS uuid AS $$ {body} $$"
            " LANGUAGE sql STABLE",
            "GRANT EXECUTE ON FUNCTION auth.uid() TO authenticated",
        )
    )


async def _raw(user_id: UUID, sql: str) -> list[Any]:
    """부모 조건 없이 쿼리해 RLS만으로 막히는지 본다."""
    async with supabase.kids_transaction(user_id) as session:
        result = await session.execute(text(sql))
        return list(result.all()) if getattr(result, "returns_rows", False) else []


@pytest.mark.parametrize("definition", sorted(AUTH_UID_DEFINITIONS))
def test_rls_sees_only_my_children(supabase_like, owner_engine, definition):
    _define_auth_uid(owner_engine, AUTH_UID_DEFINITIONS[definition])
    a, b = supabase_like
    rows = asyncio.run(_raw(a, "SELECT id FROM public.children ORDER BY id"))
    assert [r.id for r in rows] == [1, 2]
    # 부모 조건 없이 다른 부모의 자녀를 고치려 해도 RLS가 0행으로 막는다
    asyncio.run(_raw(a, "UPDATE public.children SET nickname = 'x' WHERE id = 3"))
    rows = asyncio.run(_raw(b, "SELECT nickname FROM public.children"))
    assert [r.nickname for r in rows] == ["b1"]


def test_service_reads_and_updates_through_rls(supabase_like, owner_engine):
    _define_auth_uid(owner_engine, AUTH_UID_DEFINITIONS["claim_sub"])
    a, _ = supabase_like
    children = asyncio.run(service.list_children(a))
    assert [c.id for c in children] == [1, 2]
    updated = asyncio.run(service.update_child(a, 2, UpdateChildRequest(nickname="new")))
    assert updated.nickname == "new"
    with pytest.raises(service.NotFound):
        asyncio.run(service.update_child(a, 3, UpdateChildRequest(nickname="x")))
