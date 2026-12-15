"""`navigator.sendBeacon`이 보내는 text/plain JSON 본문을 받는 라우트.

`sendBeacon(url, JSON.stringify(body))`는 Content-Type을 `text/plain`으로 보낸다.
FastAPI는 `application/json`일 때만 본문을 JSON으로 읽어 이 요청이 400이 되고, 응답을 보지 않는
프런트에서는 클릭이 조용히 사라진다. Blob에 `application/json`을 붙이면 CORS preflight가
필요해지므로(브라우저에 따라 sendBeacon이 거부됨), 서버가 text/plain도 JSON으로 읽는다.
본문 형식과 검증은 그대로이고 Content-Type 헤더만 바꿔서 넘긴다.
"""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute

from app.core.deprecation import DeprecatedRoute


class TextPlainJsonRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
            if media_type == "text/plain":
                headers = [(k, v) for k, v in request.scope["headers"] if k != b"content-type"]
                headers.append((b"content-type", b"application/json"))
                request = Request({**request.scope, "headers": headers}, request.receive)
            return await original(request)

        return handler


class DeprecatedTextPlainJsonRoute(DeprecatedRoute, TextPlainJsonRoute):
    """구버전 /api/clicks용: text/plain JSON 변환과 Deprecation: true 헤더를 함께 적용한다."""
