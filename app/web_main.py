"""웹(bookok-web) 전용 앱. Vercel에 배포한다(`pyproject.toml`의 `[tool.vercel]`).

웹이 부르는 경로만 연다: 웹 모듈(추천·피드백·클릭)과 공통 모듈의 도서관 소장·대출 조회.
회원 인증·키즈·성인 앱 경로는 Cloud Run의 전체 앱(`app.main:app`)에만 있다.
"""

from app.factory import create_app
from app.modules.common.libraries.router import legacy_router as libraries_legacy_router
from app.modules.common.libraries.router import v1_router as libraries_v1_router
from app.modules.web import db as web_db
from app.modules.web.router import legacy_router as web_legacy_router
from app.modules.web.router import v1_router as web_v1_router

app = create_app(
    [web_v1_router, web_legacy_router, libraries_v1_router, libraries_legacy_router],
    title="bookok-api (web)",
    startup_checks=[web_db.require_configured],  # Neon DB 없이 띄우지 않는다
)
