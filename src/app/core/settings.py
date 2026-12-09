"""Application settings loaded from environment variables."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed environment settings for MINT Job Hunt AI."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    git_sha: str = "dev"
    environment: str = "local"
    groq_api_key: str = ""
    groq_api_keys: str = ""
    core_resume_path: str = "Tanishka_Nagawade_Resume_Updated.docx"
    default_user_id: str = "tanishka"
    approval_hmac_secret: str = "default-dev-approval-secret"
    enable_real_submit: bool = False
    daily_application_cap: int = 10
    worker_kill_switch: bool = False
    allowed_origins: str = (
        "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173,http://127.0.0.1:5173"
    )

    def cors_origins(self) -> list[str]:
        """Return strictly configured CORS origins (never wildcard `*`)."""
        return [
            origin.strip()
            for origin in self.allowed_origins.split(",")
            if origin.strip() and origin.strip() != "*"
        ]

    def active_groq_api_key(self) -> str:
        """Return the configured default Groq API key."""
        if self.groq_api_key.strip():
            return self.groq_api_key.strip()
        if self.groq_api_keys.strip():
            return self.groq_api_keys.split(",")[0].strip()
        return ""


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
