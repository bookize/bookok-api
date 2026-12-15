from fastapi import APIRouter, FastAPI, Response
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.core.deprecation import DeprecatedRoute


def _make_app() -> FastAPI:
    app = FastAPI()
    router = APIRouter(route_class=DeprecatedRoute)

    @router.get("/ok")
    async def ok() -> dict[str, bool]:
        return {"ok": True}

    @router.post("/empty", status_code=204)
    async def empty() -> Response:
        return Response(status_code=204)

    @router.get("/missing")
    async def missing() -> JSONResponse:
        return JSONResponse(status_code=404, content={"error": "not_found"})

    app.include_router(router)
    return app


def test_deprecated_route_adds_header_to_json_204_and_error_responses() -> None:
    client = TestClient(_make_app())

    r_ok = client.get("/ok")
    assert r_ok.status_code == 200
    assert r_ok.headers["Deprecation"] == "true"

    r_empty = client.post("/empty")
    assert r_empty.status_code == 204
    assert r_empty.headers["Deprecation"] == "true"

    r_missing = client.get("/missing")
    assert r_missing.status_code == 404
    assert r_missing.headers["Deprecation"] == "true"
