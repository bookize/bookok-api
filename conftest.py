"""모든 테스트 공통 준비.

`/api/*`는 게이트웨이 공유 시크릿 헤더가 있어야 열린다(app/core/auth.py). 테스트마다 헤더를
붙이는 대신 `TestClient`가 기본으로 그 헤더를 보내게 한다. 모듈 최상단에서 만드는 클라이언트도
있어서, 패치는 fixture가 아니라 이 파일을 불러올 때 한 번 건다(테스트 프로세스에서만 쓰인다).
시크릿 값은 테스트마다 fixture가 설정한다. 헤더 없는 요청을 보려는 테스트는
`del client.headers[GATEWAY_HEADER]`로 헤더를 뺀다.
"""

import pytest
from fastapi.testclient import TestClient

from app.core.auth import GATEWAY_HEADER
from app.core.config import settings

TEST_GATEWAY_SECRET = "test-gateway-secret"

_original_init = TestClient.__init__


def _init_with_secret(self, *args, headers=None, **kwargs):
    defaults = {GATEWAY_HEADER: TEST_GATEWAY_SECRET}
    _original_init(self, *args, headers={**defaults, **(headers or {})}, **kwargs)


TestClient.__init__ = _init_with_secret  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def gateway_secret(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(settings, "gateway_shared_secret", TEST_GATEWAY_SECRET)
    return TEST_GATEWAY_SECRET
