"""정보나루 Open API 클라이언트 (BE-1). 호출 규칙은 docs/05-roles.md.

응답 감싸개({"response": {...}})와 오류 형식({"response": {"error": "..."}})은
매뉴얼에 없어 아직 가정이다. 실제 응답을 fixtures/에 받으면 _check_body를 맞춘다.
"""

import httpx

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

# 매뉴얼의 기본 URL은 http://. HTTPS 지원은 키 승인 후 확인한다(docs/05-roles.md '미확인').
BASE_URL = "http://data4library.kr/api"
TIMEOUT_SECONDS = 3.0
SOURCE = "data4library"

# 테스트에서 httpx.MockTransport로 바꿔 끼운다.
_transport: httpx.AsyncBaseTransport | None = None


async def call(endpoint: str, params: dict) -> dict:
    """정보나루 API를 호출해 JSON 본문을 돌려준다.

    authKey와 format=json(기본은 XML)을 붙이고 3초 타임아웃.
    재시도는 타임아웃·연결 오류에만 1회. HTTP 200이어도 본문이 오류면
    UpstreamUnavailable("data4library")를 던진다.
    """
    if not settings.data4library_key:
        raise UpstreamUnavailable(SOURCE, "DATA4LIBRARY_KEY not set")

    query = {**params, "authKey": settings.data4library_key, "format": "json"}
    async with httpx.AsyncClient(
        base_url=BASE_URL, timeout=TIMEOUT_SECONDS, transport=_transport
    ) as client:
        res = await _get_with_retry(client, endpoint, query)

    # 예외 메시지에 URL(authKey 포함)을 넣지 않는다.
    if res.status_code != 200:
        raise UpstreamUnavailable(SOURCE, f"{endpoint} HTTP {res.status_code}")
    try:
        body = res.json()
    except ValueError:
        raise UpstreamUnavailable(SOURCE, f"{endpoint} non-JSON body") from None
    _check_body(endpoint, body)
    return body


async def _get_with_retry(client: httpx.AsyncClient, endpoint: str, query: dict) -> httpx.Response:
    for attempt in range(2):
        try:
            return await client.get(f"/{endpoint}", params=query)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            if attempt == 1:
                raise UpstreamUnavailable(SOURCE, f"{endpoint} {type(exc).__name__}") from None
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(SOURCE, f"{endpoint} {type(exc).__name__}") from None
    raise AssertionError("unreachable")


def _check_body(endpoint: str, body: object) -> None:
    """HTTP 200이어도 본문이 오류인 경우를 거른다(형식은 가정, 실제 응답으로 확인 필요)."""
    if not isinstance(body, dict) or not isinstance(body.get("response"), dict):
        raise UpstreamUnavailable(SOURCE, f"{endpoint} unexpected body")
    if body["response"].get("error"):
        raise UpstreamUnavailable(SOURCE, f"{endpoint} error body")
