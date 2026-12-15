from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute


class DeprecatedRoute(APIRoute):
    """구버전(/api/*) 경로 응답에 Deprecation: true 헤더를 붙이는 라우트 클래스."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            response = await original(request)
            response.headers["Deprecation"] = "true"
            return response

        return custom_route_handler
