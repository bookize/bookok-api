"""키즈 전용 모듈(/api/v1/kids/*, 구버전 /api/kids/*) 라우터 통합.

모든 경로에 App Check 확인이 걸린다(모드는 `APP_CHECK_MODE_KIDS`, 키즈 앱과 웹만 허용).
"""

from fastapi import APIRouter, Depends

from app.core.deprecation import DeprecatedRoute

from .children.router import legacy_router as children_legacy_router
from .children.router import router as children_router
from .deps import require_kids_app

v1_router = APIRouter(prefix="/api/v1/kids", dependencies=[Depends(require_kids_app)])
v1_router.include_router(children_router)

legacy_router = APIRouter(
    prefix="/api/kids",
    dependencies=[Depends(require_kids_app)],
    route_class=DeprecatedRoute,
    include_in_schema=False,
)
legacy_router.include_router(children_legacy_router)
