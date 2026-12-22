"""Cloud Storage 객체 올리기·읽기(JSON API, #50 키즈 커뮤니티 이미지).

`google-cloud-storage`는 gRPC·인증 라이브러리까지 딸려 와 쓰지 않고 REST를 직접 부른다. 액세스
토큰은 Cloud Run 메타데이터 서버에서 받는다(서비스 계정에 버킷 권한이 필요하다).
로컬에서는 메타데이터 서버가 없어 실패한다(503). 객체 내용과 이름은 로그에 남기지 않는다.
"""

import time
from urllib.parse import quote

import httpx

from app.core.errors import UpstreamUnavailable

# 주소일 뿐 비밀값이 아니다
METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"  # noqa: S105
)
UPLOAD_URL = "https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o"
OBJECT_URL = "https://storage.googleapis.com/storage/v1/b/{bucket}/o/{name}"
TIMEOUT_SECONDS = 15.0
_TOKEN_MARGIN_SECONDS = 60  # 만료 직전 토큰은 다시 받는다

# 테스트에서 httpx.MockTransport로 바꿔 끼운다.
_transport: httpx.AsyncBaseTransport | None = None
_token: tuple[str, float] | None = None  # (토큰, 만료 시각 monotonic)


async def _access_token(client: httpx.AsyncClient) -> str:
    global _token
    now = time.monotonic()
    if _token is not None and now < _token[1]:
        return _token[0]
    try:
        resp = await client.get(METADATA_TOKEN_URL, headers={"Metadata-Flavor": "Google"})
        resp.raise_for_status()
        body = resp.json()
        token, expires_in = body["access_token"], float(body.get("expires_in", 0))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise UpstreamUnavailable("gcs", "metadata token") from exc
    if not isinstance(token, str) or not token:
        raise UpstreamUnavailable("gcs", "metadata token")
    _token = (token, now + max(0.0, expires_in - _TOKEN_MARGIN_SECONDS))
    return token


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=_transport)


async def upload(bucket: str, name: str, data: bytes, content_type: str) -> None:
    """객체를 만든다. 같은 이름이 있으면 덮어쓰지 않고 실패한다(ifGenerationMatch=0)."""
    async with _client() as client:
        token = await _access_token(client)
        try:
            resp = await client.post(
                UPLOAD_URL.format(bucket=bucket),
                params={"uploadType": "media", "name": name, "ifGenerationMatch": "0"},
                content=data,
                headers={"Authorization": f"Bearer {token}", "Content-Type": content_type},
            )
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("gcs", "upload") from exc
    if resp.status_code != 200:
        raise UpstreamUnavailable("gcs", f"upload {resp.status_code}")


async def download(bucket: str, name: str) -> tuple[bytes, str] | None:
    """(내용, Content-Type). 없으면 None, 그 밖의 실패는 UpstreamUnavailable."""
    url = OBJECT_URL.format(bucket=bucket, name=quote(name, safe=""))
    async with _client() as client:
        token = await _access_token(client)
        try:
            resp = await client.get(
                url, params={"alt": "media"}, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("gcs", "download") from exc
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise UpstreamUnavailable("gcs", f"download {resp.status_code}")
    return resp.content, resp.headers.get("Content-Type", "application/octet-stream")
