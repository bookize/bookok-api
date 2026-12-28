"""Firebase Authentication 계정 관리(docs/09-shared-backend.md 2장·6장).

- 삭제: 탈퇴 삭제 작업
- 로그인 제공자에 연결된 계정 찾기·만들기: 웹 카카오 로그인(#119)

Identity Toolkit REST(`accounts:delete`·`lookup`·`batchCreate`)를 직접 부른다.
`firebase-admin`은 Firestore·gRPC까지 딸려 와 쓰지 않는다. 액세스 토큰은 Cloud Run
메타데이터 서버에서 받는다(서비스 계정에 Firebase Authentication Admin 권한이 필요하다).
로컬에서는 메타데이터 서버가 없어 실패한다.
uid, 공급자 고유 ID, 응답 본문은 로그와 오류 메시지에 남기지 않는다.
"""

import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

# 주소일 뿐 비밀값이 아니다
METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"  # noqa: S105
)
DELETE_URL = "https://identitytoolkit.googleapis.com/v1/projects/{project}/accounts:delete"
ACCOUNTS_URL = "https://identitytoolkit.googleapis.com/v1/projects/{project}/accounts:{method}"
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


@dataclass(frozen=True)
class LinkedAccount:
    uid: str
    disabled: bool


async def find_linked_account(provider_id: str, raw_id: str) -> LinkedAccount | None:
    """로그인 제공자의 고유 ID(`raw_id`)가 연결된 계정. 없으면 None."""
    data = await _post(
        "lookup", {"federatedUserId": [{"providerId": provider_id, "rawId": raw_id}]}
    )
    users = data.get("users") or []
    if not users:
        return None
    try:
        for user in users:
            # 이 계정으로 로그인시키므로 정말 이 사람의 계정인지 응답에서도 확인한다
            if any(
                info.get("providerId") == provider_id and info.get("rawId") == raw_id
                for info in user["providerUserInfo"]
            ):
                return LinkedAccount(uid=user["localId"], disabled=bool(user.get("disabled")))
    except (AttributeError, KeyError, TypeError):
        pass
    raise UpstreamUnavailable("firebase", "lookup")


async def create_linked_account(uid: str, provider_id: str, raw_id: str) -> None:
    """로그인 제공자를 연결한 계정을 만든다. 이미 있는 계정은 덮어쓰지 않는다.

    같은 uid나 연결이 이미 있어 넣지 못한 것은 오류로 보지 않는다. 다른 요청이 먼저 만든 것이므로
    호출한 쪽이 `find_linked_account`로 다시 찾아 확인한다.
    """
    record = {
        "localId": uid,
        "createdAt": str(int(time.time() * 1000)),
        "providerUserInfo": [{"providerId": provider_id, "rawId": raw_id}],
    }
    await _post("batchCreate", {"users": [record], "sanityCheck": True, "allowOverwrite": False})


async def _post(method: str, body: dict[str, Any]) -> dict[str, Any]:
    project = settings.firebase_project_id
    if not project:
        raise UpstreamUnavailable("firebase", "not configured")
    return await post_json(ACCOUNTS_URL.format(project=project, method=method), body, method)


async def post_json(url: str, body: dict[str, Any], step: str) -> dict[str, Any]:
    """서비스 계정 토큰으로 Google API를 부른다. 실패하면 UpstreamUnavailable."""
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=_transport) as client:
        token = await access_token(client)
        try:
            resp = await client.post(url, json=body, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("firebase", step) from exc
    if resp.status_code != 200:
        raise UpstreamUnavailable("firebase", f"{step} {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise UpstreamUnavailable("firebase", step) from exc
    if not isinstance(data, dict):
        raise UpstreamUnavailable("firebase", step)
    return data


def _error_message(resp: httpx.Response) -> str | None:
    try:
        body = resp.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error.get("message") if isinstance(error, dict) else None
