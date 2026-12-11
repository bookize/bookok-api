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
    # X-Forwarded-For에서 믿을 프록시 수(app/core/client_ip.py). Cloud Run 직접 1, 로드밸런서 경유 2
    trusted_proxy_hops: int = 0
    # 브라우저가 직접 호출하는 웹 출처. 예: ["https://bookok.kr"]
    cors_origins: list[str] = []


settings = Settings()
