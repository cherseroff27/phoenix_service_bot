from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_env: str = "development"
    app_name: str = "phoenix_service_bot"

    # Telegram
    bot_token: SecretStr = SecretStr("")

    # PostgreSQL
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5433
    postgres_db: str = "phoenix_service_db"
    postgres_user: str = "phoenix_service_user"
    postgres_password: SecretStr

    # Test database
    test_postgres_db: str = "phoenix_service_test_db"

    # Web application
    web_host: str = "127.0.0.1"
    web_port: int = 8000
    web_secret_key: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def validate_database_settings(self):
        if self.postgres_db == self.test_postgres_db:
            raise ValueError(
                "Main and test databases must be different."
            )

        if not self.test_postgres_db.endswith("_test_db"):
            raise ValueError(
                "Test database name must end with '_test_db'."
            )

        return self

    def get_database_url(
        self,
        *,
        testing: bool = False,
    ) -> URL:
        database = (
            self.test_postgres_db
            if testing
            else self.postgres_db
        )

        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=database,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()