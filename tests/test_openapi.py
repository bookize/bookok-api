import json
from pathlib import Path

from app.main import app


def test_openapi_json_is_up_to_date():
    """스키마를 바꾸면 openapi.json도 다시 만든다(README 참고). 프런트 타입의 원천이다."""
    committed = json.loads((Path(__file__).parents[1] / "openapi.json").read_text(encoding="utf-8"))
    assert committed == app.openapi()

    responses = committed["paths"]["/api/recommendations"]["post"]["responses"]
    assert "400" in responses
    assert "503" in responses
    assert "422" not in responses

    # 소장 조회는 장애도 200(status: unavailable)으로 돌려준다
    lib = committed["paths"]["/api/books/{isbn}/libraries"]["get"]["responses"]
    assert "400" in lib
    assert "422" not in lib
    assert "503" not in lib


def test_every_api_operation_requires_the_gateway_secret():
    """/api/*는 게이트웨이 공유 시크릿이 있어야 열린다. 401과 보안 스킴이 문서에 있어야 한다."""
    spec = app.openapi()
    scheme = spec["components"]["securitySchemes"]["GatewaySecret"]
    assert scheme["type"] == "apiKey"
    assert scheme["in"] == "header"
    assert scheme["name"] == "X-Gateway-Secret"

    for path, item in spec["paths"].items():
        for method, operation in item.items():
            assert operation["security"] == [{"GatewaySecret": []}], (path, method)
            assert "401" in operation["responses"], (path, method)
