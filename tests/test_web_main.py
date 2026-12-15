"""웹 전용 앱(`app.web_main:app`, Vercel 배포)이 웹 경로만 열고 다른 모듈을 싣지 않는지 확인한다."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app as full_app
from app.web_main import app as web_app

ROOT = Path(__file__).parents[1]

# 웹 전용 앱이 여는 경로 전부. bookok-web은 구버전(/api/*)을 rewrites로 부르고, v1은 정식 경로다.
EXPECTED_PATHS = {
    "/api/recommendations",
    "/api/feedback",
    "/api/clicks",
    "/api/recommendations/{request_id}/profile",
    "/api/books/{isbn}/libraries",
    "/api/v1/recommendations",
    "/api/v1/recommendations/{request_id}/feedback",
    "/api/v1/recommendations/{request_id}/clicks",
    "/api/v1/recommendations/{request_id}/profile",
    "/api/v1/books/{isbn}/libraries",
    "/health",
}


def _paths(application) -> set[str]:
    # 포함한 라우터가 중첩되므로 iter_route_contexts로 펼쳐서 실제 경로를 얻는다.
    return {
        ctx.path or ""
        for ctx in iter_route_contexts(application.routes)
        if isinstance(ctx.route, APIRoute)
    }


def test_web_app_serves_exactly_the_web_paths() -> None:
    assert _paths(web_app) == EXPECTED_PATHS


def test_web_app_is_a_subset_of_the_full_app_without_member_routes() -> None:
    paths = _paths(web_app)
    full_paths = _paths(full_app)
    assert paths <= full_paths
    assert len(full_paths) > len(paths)
    for path in paths:
        assert "/kids" not in path
        assert "/librarian" not in path
        assert "/account" not in path
        assert "/records" not in path


def test_web_app_health() -> None:
    res = TestClient(web_app).get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_web_app_does_not_import_other_modules() -> None:
    # 이 테스트 프로세스는 이미 app.main을 불러왔으므로 새 프로세스에서 확인한다.
    code = (
        "import sys, app.web_main\n"
        "bad = sorted(m for m in sys.modules if m.startswith(("
        "'app.modules.kids', 'app.modules.bookok', 'app.modules.common.account', "
        "'app.modules.common.books', 'app.modules.common.categories', 'app.main')))\n"
        "print('\\n'.join(bad))\n"
    )
    out = subprocess.run(  # noqa: S603 - 고정된 인자로 현재 인터프리터만 실행한다
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == ""


def test_vercel_config_points_at_web_app() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    entrypoint = pyproject["tool"]["vercel"]["entrypoint"]
    assert entrypoint == "app.web_main:app"

    vercel = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
    module_file = entrypoint.split(":")[0].replace(".", "/") + ".py"
    assert set(vercel["functions"]) == {module_file}


@pytest.mark.parametrize("app", [full_app, web_app], ids=["full", "web"])
def test_app_refuses_to_start_without_web_database_url(app, monkeypatch):
    """웹 경로를 여는 앱은 WEB_DATABASE_URL 없이 시작하지 않는다(코어 DB 폴백 금지, #94)."""
    monkeypatch.setattr(settings, "web_database_url", None)
    with pytest.raises(RuntimeError, match="WEB_DATABASE_URL not set"), TestClient(app):
        pass


@pytest.mark.parametrize("app", [full_app, web_app], ids=["full", "web"])
def test_app_starts_with_web_database_url(app, monkeypatch):
    monkeypatch.setattr(settings, "web_database_url", "postgresql://u:p@localhost/webdb")
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
