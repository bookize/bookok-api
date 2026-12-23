"""Firebase Authentication 계정 삭제(탈퇴 삭제 작업, docs/09-shared-backend.md 6장).

Identity Toolkit REST(`accounts:delete`)를 직접 부른다. `firebase-admin`은 Firestore·gRPC까지
딸려 와 쓰지 않는다. 액세스 토큰은 Cloud Run 메타데이터 서버에서 받는다(작업의 서비스 계정에
Firebase Authentication Admin 권한이 필요하다). 로컬에서는 메타데이터 서버가 없어 실패한다.
uid와 응답 본문은 로그에 남기지 않는다.
"""

import time

import httpx

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

# 주소일 뿐 비밀값이 아니다
METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"  # noqa: S105
)
DELETE_URL = "https://identitytoolkit.googleapis.com/v1/projects/{project}/accounts:delete"
TIMEOUT_SECONDS = 10.0
_TOKEN_MARGIN_SECONDS = 60  # 만료 직전 토큰은 다시 받는다

# 테스트에서 httpx.MockTransport로 바꿔 끼운다.
_transport: httpx.AsyncBaseTransport | None = None
_token: tuple[str, float] | None = None  # (토큰, 만료 시각 monotonic)


async def access_token(client: httpx.AsyncClient) -> str:
    """메타데이터 서버에서 받은 서비스 계정 액세스 토큰(만료 전까지 재사용)."""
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
        raise UpstreamUnavailable("firebase", "metadata token") from exc
    if not isinstance(token, str) or not token:
        raise UpstreamUnavailable("firebase", "metadata token")
    _token = (token, now + max(0.0, expires_in - _TOKEN_MARGIN_SECONDS))
    return token


async def delete_account(uid: str) -> None:
    """Firebase 계정을 지운다. 이미 없으면 성공으로 본다. 실패하면 UpstreamUnavailable."""
    project = settings.firebase_project_id
    if not project:
        raise UpstreamUnavailable("firebase", "not configured")
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=_transport) as client:
        token = await access_token(client)
        try:
            resp = await client.post(
                DELETE_URL.format(project=project),
                json={"localId": uid},
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("firebase", "delete") from exc
    if resp.status_code == 200 or _error_message(resp) == "USER_NOT_FOUND":
        return
    raise UpstreamUnavailable("firebase", f"delete {resp.status_code}")


def _error_message(resp: httpx.Response) -> str | None:
    try:
        body = resp.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error.get("message") if isinstance(error, dict) else None
