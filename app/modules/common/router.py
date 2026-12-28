"""공통 모듈(account, auth, books, categories, libraries) 라우터 통합."""

from fastapi import APIRouter

from .account.router import legacy_router as account_legacy_router
from .account.router import v1_router as account_v1_router
from .auth.router import v1_router as auth_v1_router
from .books.router import legacy_router as books_legacy_router
from .books.router import v1_router as books_v1_router
from .categories.router import legacy_router as categories_legacy_router
from .categories.router import v1_router as categories_v1_router
from .libraries.router import legacy_router as libraries_legacy_router
from .libraries.router import v1_router as libraries_v1_router

v1_router = APIRouter()
v1_router.include_router(libraries_v1_router)
v1_router.include_router(auth_v1_router)
v1_router.include_router(account_v1_router)
v1_router.include_router(categories_v1_router)
v1_router.include_router(books_v1_router)

legacy_router = APIRouter(include_in_schema=False)
legacy_router.include_router(libraries_legacy_router)
legacy_router.include_router(account_legacy_router)
legacy_router.include_router(categories_legacy_router)
legacy_router.include_router(books_legacy_router)
