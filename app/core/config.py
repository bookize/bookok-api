from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    data4library_key: str | None = None
    yes24_key: str | None = None
    # 홈 베스트셀러·신간에 쓰는 예스24 카테고리 ID(Hono와 같은 기본값). 실제 키로 확인하고 조정한다
    yes24_home_category: str = "001001"
    ai_api_key: str | None = None
    ai_base_url: str | None = None
    embedding_model: str = "text-embedding-3-small"
    llm_model: str = "gpt-4o-mini"
    database_url: str | None = None
    # 웹(bookok-web) 전용 Neon Postgres 접속 주소. 웹 경로를 여는 앱은 이 값 없이 시작하지 않는다
    web_database_url: str | None = None
    # X-Forwarded-For에서 믿을 프록시 수(app/core/client_ip.py). Cloud Run 직접 1, 로드밸런서 경유 2
    trusted_proxy_hops: int = 0
    # 브라우저가 직접 호출하는 웹 출처. 예: ["https://bookok.kr"]
    cors_origins: list[str] = []
    # 로그인 토큰 검증(docs/09-shared-backend.md 2장). 비우면 그 토큰은 401로 거절한다
    firebase_project_id: str | None = None
    # 전환기(#53 전) 키즈 앱의 Supabase 토큰. URL은 https://<프로젝트>.supabase.co
    supabase_url: str | None = None
    supabase_jwt_secret: str | None = None  # HS256 서명 키(Secret Manager)
    # 트랜잭션마다 DB 역할(api_core·api_kids)과 app.user_id를 건다(docs/09-shared-backend.md 3장).
    # 운영 DB에 역할과 권한 없는 로그인 사용자를 준비한 뒤에만 켠다.
    # 그전에 켜면 모든 쿼리가 실패한다
    db_role_switch: bool = False
    # 앱 구분(App Check, docs/09-shared-backend.md 4장). 프로젝트 번호는 iss·aud 검증용
    firebase_project_number: str | None = None
    # Firebase 앱 ID → 앱 종류. 예: {"1:899...:ios:abc": "kids", "1:899...:web:def": "web"}
    app_check_app_ids: dict[str, Literal["kids", "adult", "web"]] = {}
    # /api/kids/*의 App Check: off(검사 안 함), log(검증해 결과만 기록), enforce(키즈 앱·웹만 통과)
    app_check_mode_kids: Literal["off", "log", "enforce"] = "off"
    # 전환기(#52 전) 키즈 데이터가 있는 Supabase Postgres. 꺼져 있으면 /api/kids/*는 503이고
    # Supabase에 연결하지 않는다(운영 중인 키즈 앱에 영향 없음)
    kids_supabase_enabled: bool = False
    supabase_database_url: str | None = None  # Supavisor 세션 모드 접속(Secret Manager)
    # 키즈 API(/api/v1/kids/*)가 Cloud SQL `kids` 스키마를 쓴다(#50). 켜면 자녀 조회·수정도 Supabase
    # 대신 Cloud SQL을 읽는다. 꺼져 있으면 Cloud SQL 기반 키즈 API(자녀 추가·삭제, 독서 기록·목표,
    # 찜, 서평)는 503이다. #52 운영 이관과 키즈 앱 2.0.0 출시 때 켠다
    kids_cloudsql_enabled: bool = False
    # 키즈 커뮤니티 이미지 버킷(공개 접근 차단, docs/07-operations.md).
    # 비어 있으면 이미지 올리기·보기는 503.
    # 서비스 계정에 이 버킷의 objectCreator·objectViewer가 필요하다
    kids_community_bucket: str | None = None
    # 문해력 진단 세션 토큰의 HMAC 서명 키(Secret Manager, #50). 비어 있으면 문해력 진단 API는 503
    kids_literacy_session_secret: str | None = None
    # 탈퇴 삭제 작업이 이관 회원의 Supabase 계정을 지울 때만 쓴다(Secret Manager, #52까지).
    # 비어 있으면 Supabase 계정 삭제는 하지 않고 재시도 목록에 남긴다
    supabase_service_role_key: str | None = None
    # 탈퇴할 때 Sign in with Apple 토큰 해지(docs/09-shared-backend.md 6장).
    # 키(.p8)는 Secret Manager. 비어 있으면 Apple 회원의 탈퇴는 503(해지 없이 탈퇴하지 않는다)
    apple_team_id: str | None = None
    apple_key_id: str | None = None
    apple_private_key: str | None = None
    # 앱 종류 → Apple client_id. 앱은 번들 ID, 웹은 Services ID. 예: {"kids": "kr.bookok.kids"}
    apple_client_ids: dict[Literal["kids", "adult", "web"], str] = {}
    # 웹 로그인(키즈 Android)의 code를 교환할 때 보낸다. 앱의 인가 요청에 쓴 주소와 같아야 한다
    apple_redirect_uri: str = "https://api.bookok.kr/api/v1/auth/apple/callback"
    # 웹 카카오 로그인(POST /api/v1/auth/kakao, #119). REST 키나 redirect 목록이 비어 있으면 503.
    # REST 키는 웹이 인가 요청에 쓰는 키(ID 토큰의 aud)다. Firebase `oidc.kakao`의 클라이언트 ID는
    # 네이티브 앱 키이며 이 값으로 바꾸지 않는다(키즈 앱 로그인이 막힌다)
    kakao_rest_api_key: str | None = None
    # 정확히 일치하는 주소만 받는다. 예: ["https://www.bookok.kr/admin/kakao/callback"]
    kakao_redirect_uris: list[str] = []
    kakao_client_secret: str | None = None  # 카카오 콘솔에서 켰을 때만(Secret Manager)


settings = Settings()
