from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.core.accesslog import install_access_log_filter
from app.core.errors import register_error_handlers
from app.features.engagement.router import router as engagement_router
from app.features.recommendations.router import router as recommendations_router

app = FastAPI(title="bookok-api")
install_access_log_filter()  # uvicorn access log에 클라이언트 IP를 남기지 않는다
register_error_handlers(app)
app.include_router(recommendations_router)
app.include_router(engagement_router)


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
