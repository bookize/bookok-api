"""문해력 진단 세션 토큰(서버 상태 없음). 키즈 Edge `literacy-test`의 세션 토큰을 옮겼다.

`v1|회원|자녀|지문|발급 시각(ms)|nonce|낱말 문항 id(쉼표)|서명`. HMAC-SHA256으로 서명한다.
- 지문을 내준 시각을 서명해 두어, 제출할 때 실제 경과 시간으로 읽기 시간을 확인한다
- nonce는 보기 섞기 시드이자 한 번만 제출하게 하는 식별자다(`literacy_assessments.session_nonce`
  유니크 인덱스, 옛 `literacy_session_nonces` 테이블을 대신한다)
- 회원·자녀가 다르거나 2시간이 지나면 받지 않는다. 토큰은 로그에 남기지 않는다
"""

import hashlib
import hmac
import time
from dataclasses import dataclass
from uuid import UUID

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

VERSION = "v1"
SESSION_TTL_SECONDS = 2 * 60 * 60


class InvalidSession(Exception):
    """서명·회원·자녀가 맞지 않거나 만료된 토큰이다. 400 invalid_session."""


@dataclass(frozen=True)
class Session:
    passage_id: UUID
    nonce: UUID
    word_ids: tuple[UUID, ...]
    elapsed_seconds: int


def _secret() -> bytes:
    secret = (settings.kids_literacy_session_secret or "").strip()
    if not secret:
        raise UpstreamUnavailable("kids_store", "literacy_session_secret")
    return secret.encode()


def _sign(payload: str) -> str:
    return hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()


def _now_ms() -> int:
    return int(time.time() * 1000)


def issue(user_id: UUID, child_id: int, passage_id: UUID, nonce: UUID, word_ids: list[UUID]) -> str:
    words = ",".join(str(w) for w in word_ids)
    payload = f"{VERSION}|{user_id}|{child_id}|{passage_id}|{_now_ms()}|{nonce}|{words}"
    return f"{payload}|{_sign(payload)}"


def verify(token: str, user_id: UUID, child_id: int) -> Session:
    if not token.isascii():  # compare_digest는 ASCII 아닌 str이면 TypeError(500)다
        raise InvalidSession
    parts = token.split("|")
    if len(parts) != 8:
        raise InvalidSession
    version, uid, cid, pid, issued, nonce, words, sig = parts
    if not hmac.compare_digest(_sign("|".join(parts[:7])), sig):
        raise InvalidSession
    if version != VERSION or uid != str(user_id) or cid != str(child_id):
        raise InvalidSession
    try:
        elapsed_ms = _now_ms() - int(issued)
        word_ids = tuple(UUID(w) for w in words.split(",")) if words else ()
        session = Session(UUID(pid), UUID(nonce), word_ids, elapsed_ms // 1000)
    except ValueError:
        raise InvalidSession from None
    if not 0 <= elapsed_ms <= SESSION_TTL_SECONDS * 1000:
        raise InvalidSession
    return session
