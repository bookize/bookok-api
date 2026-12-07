from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.core.errors import register_error_handlers
from app.core.logging import install_log_filters
from app.features.engagement.router import router as engagement_router
from app.features.libraries.router import router as libraries_router
from app.features.recommendations.router import router as recommendations_router

install_log_filters()  # uvicorn access log에 클라이언트 IP와 동네(region 쿼리)를 남기지 않는다

app = FastAPI(title="bookok-api")
register_error_handlers(app)
app.include_router(recommendations_router)
app.include_router(engagement_router)
app.include_router(libraries_router)


def custom_openapi() -> dict[str, Any]:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            if isinstance(operation, dict):
                operation.get("responses", {}).pop("422", None)
    schemas = schema.get("components", {}).get("schemas", {})
    schemas.pop("HTTPValidationError", None)
    schemas.pop("ValidationError", None)
    app.openapi_schema = schema
    return schema


app.openapi = custom_openapi
