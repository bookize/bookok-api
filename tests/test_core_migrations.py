"""코어 Cloud SQL 마이그레이션(`migrations/`)이 코어 모델과 같은 제약을 만드는지 확인한다.

DB에 연결하지 않고 `alembic upgrade head --sql`과 같은 오프라인 SQL을 만든다. 오프라인 SQL에는
지운 테이블의 CREATE 문도 남으므로, 문장을 차례로 따라가며 head 시점에 남는 테이블의 제약만 모은다.

경계: 코어 DB = `app.core.db.Base`, 웹 DB(Neon) = `migrations_web`·`WebBase`(#94).
웹 추천 테이블은 0012가 코어 DB에서 지웠다.
"""

import io
import re
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

# migrations/env.py와 같은 모델을 등록한다(이 파일만 실행해도 Base.metadata가 채워지게)
from app.core import books as _book_models  # noqa: F401
from app.core import users as _user_models  # noqa: F401
from app.core.config import settings
from app.core.db import Base
from app.modules.bookok import models as _bookok_models  # noqa: F401
from app.modules.common.account import models as _account_models  # noqa: F401
from app.modules.kids import models as _kids_models  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
CONSTRAINT_NAME = re.compile(r"CONSTRAINT (\w+)")
WEB_TABLES = (
    "recommendation_click",
    "recommendation_feedback",
    "recommendation_item",
    "recommendation_request",
)


def _offline_sql(monkeypatch, revision: str = "head", *, downgrade: bool = False) -> str:
    monkeypatch.setattr(settings, "database_url", "postgresql://user:pw@localhost/db")
    cfg = Config()  # ini 파일을 읽지 않아 로깅 설정이 다른 테스트에 번지지 않는다
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.output_buffer = io.StringIO()
    if downgrade:
        command.downgrade(cfg, revision, sql=True)
    else:
        command.upgrade(cfg, revision, sql=True)
    return cfg.output_buffer.getvalue()


def _statements(sql: str) -> list[str]:
    statements = []
    for chunk in sql.split(";\n"):
        lines = [line for line in chunk.splitlines() if not line.lstrip().startswith("--")]
        statement = "\n".join(lines).strip()
        if statement:
            statements.append(statement)
    return statements


def _constraints_at_end(sql: str) -> dict[str, set[str]]:
    """오프라인 SQL을 차례로 따라가 마지막에 남는 테이블별 제약 이름을 돌려준다."""
    tables: dict[str, set[str]] = {}
    for statement in _statements(sql):
        if m := re.match(r"CREATE TABLE ([\w.]+) \(", statement):
            tables[m[1]] = set(CONSTRAINT_NAME.findall(statement))
        elif m := re.match(r"ALTER TABLE ([\w.]+) ADD CONSTRAINT (\w+)", statement):
            tables.setdefault(m[1], set()).add(m[2])
        elif m := re.match(r"ALTER TABLE ([\w.]+) DROP CONSTRAINT (\w+)", statement):
            tables.get(m[1], set()).discard(m[2])
        elif m := re.match(r"DROP TABLE ([\w.]+)", statement):
            tables.pop(m[1], None)
    tables.pop("alembic_version", None)  # Alembic이 버전 기록용으로 만드는 테이블
    return tables


def _model_constraint_names() -> set[str]:
    names: set[str] = set()
    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        names |= set(CONSTRAINT_NAME.findall(ddl))
    return names


def test_core_migration_constraint_names_match_core_models(monkeypatch):
    tables = _constraints_at_end(_offline_sql(monkeypatch))
    migrated = set().union(*tables.values())
    assert migrated == _model_constraint_names()


def test_core_db_has_no_web_tables_or_constraints(monkeypatch):
    """웹 추천 테이블은 웹 DB에만 있다. 코어 head에는 테이블도 제약도 남지 않는다."""
    tables = _constraints_at_end(_offline_sql(monkeypatch))
    assert not set(WEB_TABLES) & {name.split(".")[-1] for name in tables}
    assert not [n for names in tables.values() for n in names if "recommendation" in n]
    assert not [t for t in Base.metadata.tables if t.startswith("recommendation")]


def test_migration_0012_drops_web_tables_child_first(monkeypatch):
    sql = _offline_sql(monkeypatch, "0011:0012")
    assert re.findall(r"DROP TABLE (\w+);", sql) == list(WEB_TABLES), sql


def test_migration_0012_downgrade_restores_tables_and_core_grants(monkeypatch):
    sql = _offline_sql(monkeypatch, "0012:0011", downgrade=True)
    assert sorted(re.findall(r"CREATE TABLE (\w+)", sql)) == sorted(WEB_TABLES), sql
    # 0003 뒤의 selection 제약과 0005의 api_core 권한·시퀀스 권한으로 되돌린다
    assert "selection in ('embedding', 'llm_rerank', 'loan_order')" in sql
    for table in WEB_TABLES:
        assert re.search(rf"GRANT [A-Z, ]+ ON public\.{table} TO api_core", sql), table
    assert "GRANT USAGE ON SEQUENCE public.recommendation_click_click_id_seq TO api_core" in sql
