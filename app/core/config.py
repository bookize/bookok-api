from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    data4library_key: str | None = None
    yes24_key: str | None = None
    ai_api_key: str | None = None
    ai_base_url: str | None = None
    embedding_model: str = "text-embedding-3-small"
    llm_model: str = "gpt-4o-mini"
    database_url: str | None = None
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


settings = Settings()
