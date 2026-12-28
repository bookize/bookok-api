"""로그인 API 스키마(/api/v1/auth)."""

from typing import Annotated

from pydantic import Field

from app.core.schema import CamelModel


class KakaoLoginRequest(CamelModel):
    code: Annotated[str, Field(min_length=1, max_length=2048, description="카카오 인증 코드")]
    redirect_uri: Annotated[
        str,
        Field(
            min_length=1,
            max_length=2048,
            description="인가 요청에 쓴 Redirect URI. 서버에 등록한 주소와 정확히 같아야 한다",
        ),
    ]
    nonce: Annotated[
        str, Field(min_length=1, max_length=256, description="인가 요청에 넣은 nonce와 같은 값")
    ]


class KakaoLoginResponse(CamelModel):
    custom_token: str = Field(
        description="Firebase 커스텀 토큰(1시간). `signInWithCustomToken`에 넣는다"
    )
