"""Configuration from the environment and .env. Secrets never appear in repr or in errors."""

import os
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[2]

ProviderChoice = Literal["auto", "anthropic_api", "claude_cli", "offline"]


class Settings(BaseModel):
    """Every value may be empty. An empty string means "not set"."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    anthropic_api_key: str = Field(default="", repr=False)
    argus_provider: ProviderChoice = "auto"
    argus_model: str = ""
    voqalize_agent_id: str = ""
    voqalize_secret_key: str = Field(default="", repr=False)
    voqalize_cortex_url: str = ""


def get_settings(env_file: Path = ROOT / ".env") -> Settings:
    """A non-empty environment variable wins over .env."""
    file_values = dotenv_values(env_file)
    values: dict[str, str] = {}
    for name in Settings.model_fields:
        key = name.upper()
        value = (os.environ.get(key) or file_values.get(key) or "").strip()
        if value:
            values[name] = value
    return Settings.model_validate(values)
