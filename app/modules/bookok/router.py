"""성인 독서 기록·AI 사서 모듈(stats, records, insights, goals, librarian) 라우터 통합."""

from fastapi import APIRouter

from .goals.router import legacy_router as goals_legacy_router
from .goals.router import v1_router as goals_v1_router
from .insights.router import v1_router as insights_v1_router
from .librarian.router import v1_router as librarian_v1_router
from .records.router import legacy_router as records_legacy_router
from .records.router import v1_router as records_v1_router
from .stats.router import legacy_router as stats_legacy_router
from .stats.router import v1_router as stats_v1_router

# 순서 주의: stats_v1_router(/api/v1/reading-records/stats)를 records_v1_router(/{record_id})보다
# 먼저 등록해야 "stats"가 record_id(UUID)로 해석되지 않는다.
v1_router = APIRouter()
v1_router.include_router(stats_v1_router)
v1_router.include_router(records_v1_router)
v1_router.include_router(insights_v1_router)
v1_router.include_router(goals_v1_router)
v1_router.include_router(librarian_v1_router)

legacy_router = APIRouter(include_in_schema=False)
legacy_router.include_router(stats_legacy_router)
legacy_router.include_router(records_legacy_router)
legacy_router.include_router(goals_legacy_router)
