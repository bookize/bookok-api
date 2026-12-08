"""게이트웨이 → bookok-api 호출 보호 (공유 시크릿 헤더).

`bookok-app` 게이트웨이만 이 API를 부르게 한다. 게이트웨이가 `X-Gateway-Secret` 헤더에
공유 시크릿(`GATEWAY_SHARED_SECRET`)을 실어 보내고, 같은 값일 때만 요청을 받는다.
시크릿이 설정되지 않았거나 비어 있으면 어떤 헤더를 보내도 거절한다(설정을 빠뜨린 운영이
인증 없이 열리지 않게 하려는 것이다). 헤더 값은 로그에 남기지 않는다.
"""

import hmac
from typing import Annotated

from fastapi import Security
from fastapi.security import APIKeyHeader

from app.core.config import settings
from app.core.errors import Unauthorized

GATEWAY_HEADER = "X-Gateway-Secret"

# auto_error=False: 거절 응답을 우리 형식(401 {"error": "unauthorized"})으로 직접 만든다.
# 이 스킴은 OpenAPI의 securitySchemes에 문서로 실린다.
_scheme = APIKeyHeader(
    name=GATEWAY_HEADER,
    scheme_name="GatewaySecret",
    auto_error=False,
    description="게이트웨이와 나눠 가진 공유 시크릿. 서버 간 호출에만 쓰고 브라우저에 두지 않는다",
)


async def require_gateway_secret(given: Annotated[str | None, Security(_scheme)]) -> None:
    """공유 시크릿이 맞지 않으면 Unauthorized를 던진다."""
    expected = (settings.gateway_shared_secret or "").strip()
    if not expected or not given:
        raise Unauthorized
    # 비교 시간이 맞은 글자 수에 따라 달라지지 않게 compare_digest를 쓴다.
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise Unauthorized
