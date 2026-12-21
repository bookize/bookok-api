"""마이그레이션 0001이 모델(명명 규칙 포함)과 같은 제약 이름을 만드는지 확인한다.

DB에 연결하지 않고 `alembic upgrade head --sql`과 같은 오프라인 SQL을 만들어 모델의
CREATE TABLE과 제약 이름을 비교한다. 실제 Neon에 적용하는 검증은 아니다.
"""

import io
import re
import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.core import db as core_db
from app.core.config import settings
from app.modules.web.db import WebBase
from app.modules.web.engagement import models as engagement_models

from .. import models

ROOT = Path(__file__).resolve().parents[5]
CONSTRAINT_NAME = re.compile(r"CONSTRAINT (\w+)")


def _migration_sql(
    monkeypatch,
    script_dir: str = "migrations_web",
    revision: str = "head",
    *,
    downgrade: bool = False,
) -> str:
    if script_dir == "migrations_web":
        monkeypatch.setattr(settings, "web_database_url", "postgresql://user:pw@localhost/db")
    else:
        monkeypatch.setattr(settings, "database_url", "postgresql://user:pw@localhost/db")
    cfg = Config()  # ini 파일을 읽지 않아 로깅 설정이 다른 테스트에 번지지 않는다
    cfg.set_main_option("script_location", str(ROOT / script_dir))
    cfg.output_buffer = io.StringIO()
    if downgrade:
        command.downgrade(cfg, revision, sql=True)
    else:
        command.upgrade(cfg, revision, sql=True)
    return cfg.output_buffer.getvalue()


def _model_constraint_names(*tables) -> set[str]:
    names: set[str] = set()
    for table in tables:
        ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        names |= set(CONSTRAINT_NAME.findall(ddl))
    return names


def test_web_migration_constraint_names_match_models(monkeypatch):
    assert models.RecommendationItem  # 모델이 WebBase.metadata에 등록되도록 import 유지
    assert engagement_models.RecommendationFeedback
    migrated = set(CONSTRAINT_NAME.findall(_migration_sql(monkeypatch, "migrations_web")))
    migrated.discard("alembic_version_pkc")  # Alembic이 버전 기록용으로 만드는 테이블
    assert migrated == _model_constraint_names(*WebBase.metadata.sorted_tables)
    assert "uq_recommendation_item_request_id_isbn" in migrated


WEB_ONLY_TABLES = {"recommendation_profile"}


def test_unified_migration_constraint_names_match_models(monkeypatch):
    assert models.RecommendationItem
    assert engagement_models.RecommendationFeedback
    # 0012가 코어 DB의 웹 테이블을 지우기 전(0011)까지 코어 마이그레이션이 모델과 같았는지 본다
    migrated = set(CONSTRAINT_NAME.findall(_migration_sql(monkeypatch, "migrations", "0011")))
    migrated.discard("alembic_version_pkc")
    # 웹 DB를 Neon으로 나눈 뒤 생긴 웹 전용 테이블은 코어 Cloud SQL 마이그레이션에 넣지 않는다.
    expected = _model_constraint_names(
        *core_db.Base.metadata.sorted_tables,
        *(t for t in WebBase.metadata.sorted_tables if t.name not in WEB_ONLY_TABLES),
    )
    assert migrated == expected
    assert "uq_recommendation_item_request_id_isbn" in migrated


WEB_TABLES = (
    "recommendation_click",
    "recommendation_feedback",
    "recommendation_item",
    "recommendation_request",
)


def test_migration_0012_drops_web_tables_from_core_db(monkeypatch):
    """웹 테이블은 웹 DB(Neon)에만 있다. 코어 DB에서는 0012가 4개를 자식부터 지운다."""
    sql = _migration_sql(monkeypatch, "migrations", "0011:0012")
    dropped = re.findall(r"DROP TABLE (\w+);", sql)
    assert dropped == list(WEB_TABLES), sql


def test_migration_0012_downgrade_restores_tables_and_core_grants(monkeypatch):
    sql = _migration_sql(monkeypatch, "migrations", "0012:0011", downgrade=True)
    created = re.findall(r"CREATE TABLE (\w+)", sql)
    assert sorted(created) == sorted(WEB_TABLES), sql
    # 0003 뒤의 selection 제약과 0005의 api_core 권한·시퀀스 권한으로 되돌린다
    assert "selection in ('embedding', 'llm_rerank', 'loan_order')" in sql
    for table in WEB_TABLES:
        assert re.search(rf"GRANT [A-Z, ]+ ON public\.{table} TO api_core", sql), table
    assert "GRANT USAGE ON SEQUENCE public.recommendation_click_click_id_seq TO api_core" in sql


def test_migration_0003_downgrade_clears_llm_rerank_and_restores_valid_check(monkeypatch):
    for script_dir in ("migrations_web", "migrations"):
        sql = _migration_sql(monkeypatch, script_dir, "0003:0002", downgrade=True)
        update_match = re.search(
            r"UPDATE\s+recommendation_request\s+SET\s+selection\s*=\s*NULL\s+"
            r"WHERE\s+selection\s*=\s*'llm_rerank'",
            sql,
            re.IGNORECASE,
        )
        constraint_match = re.search(
            r"ADD CONSTRAINT ck_recommendation_request_selection CHECK "
            r"\(selection in \('embedding', 'loan_order'\)\);",
            sql,
            re.IGNORECASE,
        )
        assert update_match, sql
        assert constraint_match, sql
        assert update_match.start() < constraint_match.start(), sql
        assert "NOT VALID" not in sql.upper(), sql


def test_migration_0003_downgrade_update_allows_subsequent_purge_update(monkeypatch):
    """downgrade UPDATE 후 옛 CHECK 제약 아래에서도 concern=NULL UPDATE(purge)가 통과한다."""
    sql = _migration_sql(monkeypatch, "migrations_web", "0003:0002", downgrade=True)
    update_stmt = re.search(
        r"(UPDATE\s+recommendation_request\s+SET\s+selection\s*=\s*NULL\s+"
        r"WHERE\s+selection\s*=\s*'llm_rerank')",
        sql,
        re.IGNORECASE,
    )
    assert update_stmt, sql

    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE recommendation_request (
            request_id TEXT PRIMARY KEY,
            concern TEXT,
            selection TEXT CHECK (selection in ('embedding', 'llm_rerank', 'loan_order'))
        )
        """
    )
    conn.executemany(
        "INSERT INTO recommendation_request (request_id, concern, selection) VALUES (?, ?, ?)",
        [
            ("r1", "고민1", "llm_rerank"),
            ("r2", "고민2", "embedding"),
            ("r3", "고민3", "loan_order"),
        ],
    )
    conn.execute(update_stmt.group(1))
    rows = conn.execute(
        "SELECT request_id, concern, selection FROM recommendation_request ORDER BY request_id"
    ).fetchall()
    assert rows == [
        ("r1", "고민1", None),
        ("r2", "고민2", "embedding"),
        ("r3", "고민3", "loan_order"),
    ]

    # 옛 CHECK 제약(0002)으로 복원된 테이블에서도 jobs.purge(concern=NULL UPDATE)가 통과해야 한다
    conn.execute(
        """
        CREATE TABLE recommendation_request_0002 (
            request_id TEXT PRIMARY KEY,
            concern TEXT,
            selection TEXT CHECK (selection in ('embedding', 'loan_order'))
        )
        """
    )
    conn.executemany(
        "INSERT INTO recommendation_request_0002 (request_id, concern, selection) VALUES (?, ?, ?)",
        rows,
    )
    conn.execute("UPDATE recommendation_request_0002 SET concern = NULL WHERE request_id = 'r1'")
    purged = conn.execute(
        "SELECT concern, selection FROM recommendation_request_0002 WHERE request_id = 'r1'"
    ).fetchone()
    assert purged == (None, None)
    conn.close()
