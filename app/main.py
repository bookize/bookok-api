"""전체 앱. Cloud Run에 배포한다(웹·공통·키즈·성인 앱 경로 모두)."""

from app.factory import CORS_HEADERS, CORS_METHODS, add_cors, create_app
from app.modules.bookok.router import legacy_router as bookok_legacy_router
from app.modules.bookok.router import v1_router as bookok_v1_router
from app.modules.common.router import legacy_router as common_legacy_router
from app.modules.common.router import v1_router as common_v1_router
from app.modules.kids.router import legacy_router as kids_legacy_router
from app.modules.kids.router import v1_router as kids_v1_router
from app.modules.web import db as web_db
from app.modules.web.router import legacy_router as web_legacy_router
from app.modules.web.router import v1_router as web_v1_router

__all__ = ["CORS_HEADERS", "CORS_METHODS", "add_cors", "app"]

app = create_app(
    [
        web_v1_router,
        web_legacy_router,
        common_v1_router,
        common_legacy_router,
        kids_v1_router,
        kids_legacy_router,
        bookok_v1_router,
        bookok_legacy_router,
    ],
    startup_checks=[web_db.require_configured],  # 웹 경로는 Neon DB 없이 띄우지 않는다
)
