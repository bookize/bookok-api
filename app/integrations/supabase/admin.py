"""전환기(#52 전) Supabase Auth 계정 삭제(탈퇴 삭제 작업, docs/09-shared-backend.md 6장).

Firebase로 탈퇴한 이관 회원의 Supabase 계정을 Auth Admin API로 지운다. 키즈 앱의 기존
`delete-account`가 마지막에 부르는 것과 같은 API다. `SUPABASE_SERVICE_ROLE_KEY`가 없으면 부르지
않는다(삭제 할 일은 남아 다음 실행에서 다시 시도한다). 회원 id와 응답 본문은 로그에 남기지 않는다.
"""

from uuid import UUID

import httpx

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

TIMEOUT_SECONDS = 10.0

# 테스트에서 httpx.MockTransport로 바꿔 끼운다.
_transport: httpx.AsyncBaseTransport | None = None


async def delete_auth_user(user_id: UUID) -> None:
    """Supabase auth.users의 계정을 지운다. 이미 없으면 성공으로 본다."""
    url, key = settings.supabase_url, settings.supabase_service_role_key
    if not (url and key):
        raise UpstreamUnavailable("supabase", "not configured")
    headers = {"apikey": key}
    if key.startswith("eyJ"):  # 예전 JWT 형식 service_role 키는 Authorization에도 넣는다
        headers["Authorization"] = f"Bearer {key}"
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=_transport) as client:
        try:
            resp = await client.delete(
                f"{url.rstrip('/')}/auth/v1/admin/users/{user_id}", headers=headers
            )
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable("supabase", "admin delete") from exc
    if resp.status_code in (200, 204) or _user_not_found(resp):
        return
    raise UpstreamUnavailable("supabase", f"admin delete {resp.status_code}")


def _user_not_found(resp: httpx.Response) -> bool:
    """404 중 Auth가 "사용자 없음"이라고 답한 것만(주소가 틀린 404는 실패로 둔다)."""
    if resp.status_code != 404:
        return False
    try:
        body = resp.json()
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False
    if body.get("error_code") == "user_not_found":
        return True
    message = body.get("msg") or body.get("message") or ""
    return isinstance(message, str) and message.lower() == "user not found"
