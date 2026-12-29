"""Settings, read only from environment variables. Secrets never live in the repository."""

import base64
import re
from functools import lru_cache
from typing import Annotated

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    bot_token: str
    database_url: str  # connects as maqadi_app
    data_key: str  # base64 of 32 random bytes

    # Telegram IDs allowed to create a family. Everyone else needs an invitation.
    owner_ids: Annotated[set[int], NoDecode] = set()

    # The https address of the list screen. Leave empty to run the bot alone with polling,
    # which needs no domain and opens no port.
    public_url: str = ""
    webhook_secret: str = ""

    openrouter_api_key: str = ""
    stt_model: str = "elevenlabs/scribe-v3"
    stt_backup_model: str = "mistralai/voxtral-small-transcribe-3-0"
    text_model: str = "anthropic/claude-haiku-5.5"
    # When true, OpenRouter may only use services that keep nothing.
    require_zero_retention: bool = True

    timezone: str = "Asia/Riyadh"
    item_days: int = 90
    max_voice_seconds: int = 120
    voice_per_day: int = 60
    messages_per_minute: int = 30

    @field_validator("owner_ids", mode="before")
    @classmethod
    def split_ids(cls, value):
        if isinstance(value, str):
            return {int(part) for part in value.replace(" ", "").split(",") if part}
        return value

    @model_validator(mode="after")
    def check_public(self):
        self.public_url = self.public_url.rstrip("/")
        if self.public_url:
            if not self.public_url.startswith("https://"):
                raise ValueError("PUBLIC_URL must start with https://")
            if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", self.webhook_secret):
                raise ValueError("WEBHOOK_SECRET must be 32 or more letters, digits, _ or -")
        return self

    @field_validator("data_key")
    @classmethod
    def check_key(cls, value):
        if len(base64.b64decode(value)) != 32:
            raise ValueError("DATA_KEY must be the base64 of 32 random bytes")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
