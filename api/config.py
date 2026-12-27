"""Environment-driven configuration for the JoinerLeaver API."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse_bool(value: str | None, default: bool = True) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in {"false", "0", "no", "off"}


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    mock_mode: bool
    api_key: str
    db_path: Path
    mock_state_path: Path
    pwsh_path: str
    script_path: Path
    templates_dir: Path
    log_level: str
    max_retries: int
    base_backoff_seconds: float
    max_retry_after_seconds: float
    ps_timeout_seconds: float


def get_settings() -> Settings:
    """Build Settings from current environment variables (MOCK_MODE=true by default)."""
    return Settings(
        mock_mode=_parse_bool(os.getenv("MOCK_MODE"), default=True),
        api_key=os.getenv("JOINER_API_KEY", ""),
        db_path=Path(os.getenv("JOINER_DB_PATH", str(REPO_ROOT / "data" / "joiner_leaver.db"))),
        mock_state_path=Path(
            os.getenv("JOINER_MOCK_STATE_PATH", str(REPO_ROOT / "data" / "mock_graph_state.json"))
        ),
        pwsh_path=os.getenv("PWSH_PATH", "pwsh"),
        script_path=Path(os.getenv("JOINER_SCRIPT_PATH", str(REPO_ROOT / "scripts" / "New-Joiner.ps1"))),
        templates_dir=Path(os.getenv("JOINER_TEMPLATES_DIR", str(REPO_ROOT / "templates"))),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        max_retries=int(os.getenv("JOINER_MAX_RETRIES", "3")),
        base_backoff_seconds=float(os.getenv("JOINER_BASE_BACKOFF_SECONDS", "1.0")),
        max_retry_after_seconds=float(os.getenv("JOINER_MAX_RETRY_AFTER_SECONDS", "30.0")),
        ps_timeout_seconds=float(os.getenv("JOINER_PS_TIMEOUT_SECONDS", "30.0")),
    )
