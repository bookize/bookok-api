"""키즈 전용 모듈(/api/v1/kids/*, 구버전 /api/kids/*) 라우터 통합.

모든 경로에 App Check 확인이 걸린다(모드는 `APP_CHECK_MODE_KIDS`, 키즈 앱과 웹만 허용).
구버전 별칭은 #48의 자녀 조회·수정에만 있다.
"""

from fastapi import APIRouter, Depends

from app.core.deprecation import DeprecatedRoute

from .admin.router import router as admin_router
from .catalog.router import router as catalog_router
from .children.router import legacy_router as children_legacy_router
from .children.router import router as children_router
from .community.router import router as community_router
from .deps import require_kids_app
from .librarian.router import router as librarian_router
from .literacy.router import router as literacy_router
from .popups.router import router as popups_router
from .read_books.router import router as read_books_router
from .reading_goals.router import router as reading_goals_router
from .reading_insights.router import router as reading_insights_router
from .recommendations.router import router as recommendations_router
from .reviews.router import router as reviews_router
from .scraps.router import router as scraps_router

v1_router = APIRouter(prefix="/api/v1/kids", dependencies=[Depends(require_kids_app)])
v1_router.include_router(children_router)
# Cloud SQL 기반 키즈 API(#50). KIDS_CLOUDSQL_ENABLED 전에는 503이고 구버전 별칭은 두지 않는다.
# 하나씩 붙인다(.github/projections의 경로 분석이 include_router 호출을 직접 읽는다)
v1_router.include_router(read_books_router)
v1_router.include_router(reading_goals_router)
v1_router.include_router(scraps_router)
v1_router.include_router(reviews_router)
v1_router.include_router(catalog_router)
v1_router.include_router(literacy_router)
v1_router.include_router(librarian_router)
v1_router.include_router(reading_insights_router)
v1_router.include_router(recommendations_router)
v1_router.include_router(community_router)
v1_router.include_router(popups_router)
# 관리자 API(/api/v1/kids/admin/*, bookok-web /admin). users.is_admin 회원만
v1_router.include_router(admin_router)

legacy_router = APIRouter(
    prefix="/api/kids",
    dependencies=[Depends(require_kids_app)],
    route_class=DeprecatedRoute,
    include_in_schema=False,
)
legacy_router.include_router(children_legacy_router)
