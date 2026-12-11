"""마이그레이션 0001이 모델(명명 규칙 포함)과 같은 제약 이름을 만드는지 확인한다.

DB에 연결하지 않고 `alembic upgrade head --sql`과 같은 오프라인 SQL을 만들어 모델의
CREATE TABLE과 제약 이름을 비교한다. 실제 Neon에 적용하는 검증은 아니다.
"""

import io
import re
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.core import db
from app.core.config import settings

from .. import models

ROOT = Path(__file__).resolve().parents[4]
CONSTRAINT_NAME = re.compile(r"CONSTRAINT (\w+)")


def _migration_sql(monkeypatch, revision: str = "head", *, downgrade: bool = False) -> str:
    monkeypatch.setattr(settings, "database_url", "postgresql://user:pw@localhost/db")
    cfg = Config()  # ini 파일을 읽지 않아 로깅 설정이 다른 테스트에 번지지 않는다
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.output_buffer = io.StringIO()
    if downgrade:
        command.downgrade(cfg, revision, sql=True)
    else:
        command.upgrade(cfg, revision, sql=True)
    return cfg.output_buffer.getvalue()


def _model_constraint_names() -> set[str]:
    names: set[str] = set()
    for table in db.Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        names |= set(CONSTRAINT_NAME.findall(ddl))
    return names


def test_migration_constraint_names_match_models(monkeypatch):
    assert models.RecommendationItem  # 모델이 Base.metadata에 등록되도록 import 유지
    migrated = set(CONSTRAINT_NAME.findall(_migration_sql(monkeypatch)))
    migrated.discard("alembic_version_pkc")  # Alembic이 버전 기록용으로 만드는 테이블
    assert migrated == _model_constraint_names()
    assert "uq_recommendation_item_request_id_isbn" in migrated


def test_migration_0003_downgrade_adds_check_constraint_not_valid(monkeypatch):
    sql = _migration_sql(monkeypatch, "0003:0002", downgrade=True)
    assert re.search(
        r"ADD CONSTRAINT ck_recommendation_request_selection CHECK "
        r"\(selection in \('embedding', 'loan_order'\)\) NOT VALID",
        sql,
        re.IGNORECASE,
    ), sql
