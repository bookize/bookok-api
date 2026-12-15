"""웹 모듈(bookok-web) 라우터 통합."""

from fastapi import APIRouter

from .engagement.router import legacy_router as engagement_legacy_router
from .engagement.router import v1_router as engagement_v1_router
from .recommendations.router import legacy_router as recommendations_legacy_router
from .recommendations.router import v1_router as recommendations_v1_router

v1_router = APIRouter()
v1_router.include_router(recommendations_v1_router)
v1_router.include_router(engagement_v1_router)

legacy_router = APIRouter(include_in_schema=False)
legacy_router.include_router(recommendations_legacy_router)
legacy_router.include_router(engagement_legacy_router)
