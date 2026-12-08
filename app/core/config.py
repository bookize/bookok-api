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
    # 게이트웨이(bookok-app)가 X-Gateway-Secret 헤더로 보내는 공유 비밀. 없으면 /api/* 전부 거절
    gateway_shared_secret: str | None = None


settings = Settings()
