from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def require_strong_secret(value: str, name: str) -> None:
    if len(value) < 32 or value.strip() != value or "change-me" in value.lower() or "replace-me" in value.lower():
        raise RuntimeError(f"{name} must be a separately generated secret of at least 32 characters")


class Settings(BaseSettings):
    app_name: str = "Senyao's LLM Benchmark"
    database_url: str = "sqlite:///./data/benchmark.db"
    tasks_dir: Path = Path("tasks")
    app_secret_key: str = Field(default="", repr=False)
    benchmark_admin_password: str = Field(default="", repr=False)
    allowed_web_origins: str = "http://127.0.0.1:18087,http://localhost:18087,http://127.0.0.1:8000,http://localhost:8000"
    allowed_provider_origins: str = ""
    allow_insecure_provider_http: bool = False

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    def validate_server_security(self) -> None:
        require_strong_secret(self.app_secret_key, "APP_SECRET_KEY")
        require_strong_secret(self.benchmark_admin_password, "BENCHMARK_ADMIN_PASSWORD")
        if self.app_secret_key == self.benchmark_admin_password:
            raise RuntimeError("Encryption and owner authentication must use independent secrets")


@lru_cache
def get_settings() -> Settings:
    return Settings()
