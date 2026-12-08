"""모든 테스트 공통 준비.

`/api/*`는 게이트웨이 공유 시크릿 헤더가 있어야 열린다(app/core/auth.py). 테스트마다 시크릿을
설정하고 헤더를 붙이는 대신, 시크릿을 고정값으로 설정하고 `TestClient`가 기본으로 그 헤더를
보내게 한다. 헤더 없는 요청을 보려는 테스트는 `del client.headers[GATEWAY_HEADER]`로 뺀다.
"""

import pytest
from fastapi.testclient import TestClient

from app.core.auth import GATEWAY_HEADER
from app.core.config import settings

TEST_GATEWAY_SECRET = "test-gateway-secret"


@pytest.fixture(autouse=True)
def gateway_secret(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(settings, "gateway_shared_secret", TEST_GATEWAY_SECRET)
    original_init = TestClient.__init__

    def init_with_secret(self, *args, headers=None, **kwargs):
        defaults = {GATEWAY_HEADER: TEST_GATEWAY_SECRET}
        original_init(self, *args, headers={**defaults, **(headers or {})}, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", init_with_secret)
    return TEST_GATEWAY_SECRET
