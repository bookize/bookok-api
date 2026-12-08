from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.schema import CamelModel

Source = Literal["data4library", "yes24", "embedding", "llm"]

_LOC_SOURCES = {"body", "query", "path", "header", "cookie"}


class ErrorResponse(CamelModel):
    error: str


class InvalidInputError(ErrorResponse):
    field: str | None = None


class UpstreamUnavailable(Exception):
    """외부 API 실패. 대체할지 503으로 끝낼지는 각 기능의 service.py가 정한다."""

    def __init__(self, source: Source, detail: str = ""):
        super().__init__(f"{source}: {detail}" if detail else source)
        self.source = source


class Unauthorized(Exception):
    """게이트웨이 공유 시크릿이 없거나 틀렸다. 401 {"error": "unauthorized"}로 응답한다."""


class RateLimited(Exception):
    """IP 기준 요청 제한을 넘었다. 429 {"error": "rate_limited"}로 응답한다."""


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def invalid_input(_: Request, exc: RequestValidationError) -> JSONResponse:
        loc = exc.errors()[0]["loc"] if exc.errors() else ()
        parts = loc[1:] if loc and loc[0] in _LOC_SOURCES else loc
        field = next((str(p) for p in reversed(parts) if isinstance(p, str)), None)
        return JSONResponse(status_code=400, content={"error": "invalid_input", "field": field})

    @app.exception_handler(UpstreamUnavailable)
    async def upstream(_: Request, exc: UpstreamUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"error": "upstream_unavailable"})

    @app.exception_handler(Unauthorized)
    async def unauthorized(_: Request, exc: Unauthorized) -> JSONResponse:
        return JSONResponse(status_code=401, content={"error": "unauthorized"})

    @app.exception_handler(RateLimited)
    async def rate_limited(_: Request, exc: RateLimited) -> JSONResponse:
        return JSONResponse(status_code=429, content={"error": "rate_limited"})
