"""API key authentication using constant-time comparison."""

from __future__ import annotations

import hmac
from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader

from api.config import Settings


api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def verify_api_key(
    provided_key: str | None,
    settings: Settings,
) -> str:
    """Validate the X-API-Key header against the configured API key.

    Fails closed if JOINER_API_KEY is unset and uses hmac.compare_digest
    to prevent timing side-channel leaks.
    """
    if not settings.api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API key authentication is not configured on the server.",
        )

    if not provided_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-API-Key header.",
        )

    if not hmac.compare_digest(provided_key.encode("utf-8"), settings.api_key.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid API key.",
        )

    return "api_key_client"


def extract_api_key(header_value: str | None = Security(api_key_header)) -> str | None:
    """FastAPI security dependency extracting the X-API-Key header."""
    return header_value
