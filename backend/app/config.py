from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MOCKPLANT_", env_file=".env", extra="ignore"
    )

    db_url: str = Field(..., description="SQLAlchemy async URL")
    jwt_secret: str = Field(..., description="JWT signing secret, >=32 chars")
    jwt_expires_min: int = Field(720, description="JWT lifetime in minutes")
    bcrypt_rounds: int = Field(12, description="bcrypt cost factor")

    @field_validator("jwt_secret")
    @classmethod
    def _check_secret(cls, v: str) -> str:
        if len(v) < 32:
            raise ValueError("jwt_secret must be at least 32 characters")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
