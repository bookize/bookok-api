"""키즈 모듈 공통 의존성(App Check 검사)."""

from typing import Annotated

from fastapi import Header

from app.core.app_check import AppKind, check_app
from app.core.config import settings

KIDS_APPS: frozenset[AppKind] = frozenset({"kids", "web"})


async def require_kids_app(
    app_check: Annotated[
        str | None,
        Header(alias="X-Firebase-AppCheck", description="Firebase App Check 토큰(키즈 앱·웹)"),
    ] = None,
) -> None:
    await check_app(app_check, settings.app_check_mode_kids, KIDS_APPS, "kids")
