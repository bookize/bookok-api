"""계정 공통 API 스키마(/api/me). 세 클라이언트(웹, 키즈 앱, 성인 앱)가 같은 API를 부른다."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.core.schema import CamelModel

# kids_community: 키즈 커뮤니티 이용 규약(옛 키즈 앱 profiles.eula_agreed_at).
# 키즈 글·댓글 쓰기에 필요
ConsentType = Literal[
    "terms", "privacy", "age14", "marketing", "concern_ai", "kids_terms", "kids_community"
]
AppName = Literal["kids", "adult", "web"]
Nickname = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]


class MeResponse(CamelModel):
    id: UUID
    nickname: str | None
    auth_provider: str
    """가입할 때 쓴 로그인 제공자(google, apple, kakao 등)"""
    created_at: datetime


class UpdateMeRequest(CamelModel):
    nickname: Nickname


class ConsentRequest(CamelModel):
    consent_type: ConsentType
    """concern_ai: 고민의 AI 처리, kids_terms: 키즈 약관, kids_community: 키즈 커뮤니티 이용 규약
    (키즈 글·댓글 쓰기에 필요)"""
    version: Annotated[str, Field(min_length=1, max_length=50)]
    """동의한 약관의 버전"""
    app: AppName
    """동의를 받은 앱"""


class ConsentResponse(CamelModel):
    consent_type: ConsentType
    version: str
    app: AppName
    agreed_at: datetime
    withdrawn_at: datetime | None


class DeleteMeRequest(CamelModel):
    """탈퇴 요청. Apple로 로그인한 적 있는 회원만 두 값을 보낸다.

    앱이 탈퇴 직전에 Apple 로그인을 다시 받아 얻은 authorization code(5분 안에 1번만 쓸 수 있다)와,
    그 code를 받은 앱. 서버가 앱에 맞는 client_id로 토큰을 바꿔 바로 해지한다.
    """

    app: AppName | None = None
    """code를 받은 앱. 키즈 Android는 웹 방식으로 로그인하므로 web"""
    apple_authorization_code: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]
        | None
    ) = None


class DeletionResponse(CamelModel):
    deleted_at: datetime
    """탈퇴 요청 시각"""
    purge_after: datetime
    """이 시각 뒤 회원 데이터를 지운다. 그전에는 복구할 수 있다"""
