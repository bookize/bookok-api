"""정보나루 Open API 클라이언트 (BE-1). 약관은 docs/design.md '외부 데이터와 약관'.

응답은 {"response": {...}}로 감싸 오고, 오류도 HTTP 200에
{"response": {"errCode": "...", "error": "..."}}로 온다(실제 샘플은 fixtures/).

- 숫자가 문자열로 오고, 결과가 없으면 `docs` 키 자체가 없다
- `libSrchByBook`은 `isbn13`이 아니라 `isbn` 파라미터를 쓴다. 대출 여부가 없어
  `bookExist`를 따로 부른다
- `9780000000002`는 ISBN 없는 자료에 도서관이 붙이는 자리표시 번호다. 체크섬은 맞다
- 대출 여부는 전날 기준, 소장 정보는 월 단위로 갱신된다
- 인기 대출은 빌린 회원의 연령이 기준이라 성인 연령에도 아동 도서가 많다
"""

import logging
from typing import NoReturn

import httpx

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

# 매뉴얼에는 http://로 적혀 있지만 HTTPS도 된다(authKey를 평문으로 보내지 않기 위해).
# loanItemSrch 실응답이 3초를 자주 넘어(최대 ~13초) 8초로 여유를 둔다.
# 소장 도서관 조회(libSrchByBook·bookExist)는 사용자가 책을 펼칠 때만 부른다.
BASE_URL = "https://data4library.kr/api"
TIMEOUT_SECONDS = 8.0
SOURCE = "data4library"

log = logging.getLogger(__name__)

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
        _fail(endpoint, f"HTTP {res.status_code}")
    try:
        body = res.json()
    except ValueError:
        body = None
    if body is None:
        _fail(endpoint, "non-JSON body")
    _check_body(endpoint, body)
    return body


async def _get_with_retry(client: httpx.AsyncClient, endpoint: str, query: dict) -> httpx.Response:
    # httpx 예외는 메시지에 URL(authKey 포함)이 들어갈 수 있어 예외 체인에 남기지 않는다:
    # except 블록 밖에서 _fail을 불러 __context__가 붙지 않게 한다.
    reason = ""
    for _ in range(2):
        try:
            return await client.get(f"/{endpoint}", params=query)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            reason = f"{type(exc).__name__} after retry"
        except httpx.HTTPError as exc:
            reason = type(exc).__name__
            break
    _fail(endpoint, reason)


def _check_body(endpoint: str, body: object) -> None:
    """HTTP 200이어도 본문이 오류인 경우를 거른다(errCode·error, fixtures/error_*.json)."""
    if not isinstance(body, dict) or not isinstance(body.get("response"), dict):
        _fail(endpoint, "unexpected body")
    resp = body["response"]
    if resp.get("error") or resp.get("errCode"):
        _fail(endpoint, f"errCode={resp.get('errCode') or 'unknown'}")


def _fail(endpoint: str, reason: str) -> NoReturn:
    """실패 원인을 남기고 UpstreamUnavailable을 던진다.

    타임아웃 비율을 보고 타임아웃 상향·캐시 워밍업을 정하려고 경고 로그로 남긴다.
    URL(authKey 포함)과 요청 파라미터는 남기지 않는다.
    """
    log.warning("data4library %s failed: %s", endpoint, reason)
    raise UpstreamUnavailable(SOURCE, f"{endpoint} {reason}")
