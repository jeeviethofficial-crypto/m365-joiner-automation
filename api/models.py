"""Pydantic models and strict input validation for JoinerLeaver."""

from __future__ import annotations

import re
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


Department = Literal["Engineering", "Finance", "HR", "Sales", "Operations"]

_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z\s'-]{0,49}$")
_UPN_PATTERN = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_SKU_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ACTOR_PATTERN = re.compile(r"^[A-Za-z0-9._%+@ -]{2,120}$")


class JoinerCreateRequest(BaseModel):
    """Validated payload for onboarding a new joiner."""

    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(..., min_length=1, max_length=50)
    last_name: str = Field(..., min_length=1, max_length=50)
    user_principal_name: str = Field(..., min_length=5, max_length=120)
    department: Department
    license_sku: str | None = Field(default=None, max_length=64)
    requested_by: str = Field(..., min_length=2, max_length=120)
    what_if: bool = False

    @field_validator("first_name", "last_name")
    @classmethod
    def validate_person_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not _NAME_PATTERN.match(cleaned):
            raise ValueError("Name must start with a letter and contain only letters, spaces, hyphens, or apostrophes.")
        return cleaned

    @field_validator("user_principal_name")
    @classmethod
    def validate_upn(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _UPN_PATTERN.match(cleaned):
            raise ValueError("user_principal_name must be a valid email/UPN format.")
        return cleaned

    @field_validator("license_sku")
    @classmethod
    def validate_license_sku(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _SKU_PATTERN.match(cleaned):
            raise ValueError("license_sku may only contain letters, digits, hyphens, and underscores.")
        return cleaned

    @field_validator("requested_by")
    @classmethod
    def validate_requested_by(cls, value: str) -> str:
        cleaned = value.strip()
        if not _ACTOR_PATTERN.match(cleaned):
            raise ValueError("requested_by contains disallowed characters.")
        return cleaned


class ActionSummary(BaseModel):
    """Per-step outcome from New-Joiner.ps1."""

    user: str
    group: str
    license: str


class AuditEvent(BaseModel):
    """Audit log row stored in SQLite."""

    id: int
    joiner_id: str
    who: str
    what: str
    when: str
    result: str
    details: dict[str, Any]


class JoinerResponse(BaseModel):
    """API response representing an onboarding run and its audit trail."""

    id: str
    status: str
    mock_mode: bool
    what_if: bool
    user_principal_name: str
    user_id: str | None = None
    department: str
    group_name: str
    license_sku: str | None = None
    actions: ActionSummary | None = None
    requested_by: str
    attempts: int
    welcome_email_html: str | None = None
    error: dict[str, Any] | None = None
    created_at: str
    updated_at: str
    audit_logs: list[AuditEvent] = Field(default_factory=list)
