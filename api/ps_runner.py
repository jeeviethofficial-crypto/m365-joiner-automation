"""Safe PowerShell subprocess runner with transient-only retry and Graph rate-limit respect."""

from __future__ import annotations

import json
import logging
import os
import random
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Callable

from api.config import Settings
from api.models import JoinerCreateRequest


logger = logging.getLogger("joiner_leaver")


class ProvisioningError(Exception):
    """Error raised when New-Joiner.ps1 fails."""

    def __init__(
        self,
        message: str,
        code: str,
        status_code: int,
        is_transient: bool,
        attempts: int,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.is_transient = is_transient
        self.attempts = attempts
        self.retry_after_seconds = retry_after_seconds

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "statusCode": self.status_code,
            "isTransient": self.is_transient,
            "retryAfterSeconds": self.retry_after_seconds,
            "attempts": self.attempts,
        }


@dataclass(frozen=True)
class ProvisioningOutcome:
    """Successful parsed output from New-Joiner.ps1."""

    raw_result: dict[str, Any]
    attempts: int


def build_powershell_args(payload: JoinerCreateRequest, settings: Settings) -> list[str]:
    """Construct an explicit argument list for PowerShell (never a shell string)."""
    args = [
        settings.pwsh_path,
        "-NoProfile",
        "-NonInteractive",
        "-File",
        str(settings.script_path),
        "-FirstName",
        payload.first_name,
        "-LastName",
        payload.last_name,
        "-UserPrincipalName",
        payload.user_principal_name,
        "-Department",
        payload.department,
    ]
    if payload.license_sku:
        args.extend(["-LicenseSku", payload.license_sku])
    if settings.mock_mode:
        args.extend(["-MockStatePath", str(settings.mock_state_path)])
    if payload.what_if:
        args.append("-WhatIf")
    return args


def _compute_wait_seconds(
    attempt: int,
    retry_after_seconds: int | None,
    settings: Settings,
    jitter_fn: Callable[[float, float], float],
) -> float:
    if retry_after_seconds is not None and retry_after_seconds >= 0:
        return min(float(retry_after_seconds), settings.max_retry_after_seconds)
    exponential = settings.base_backoff_seconds * (2 ** (attempt - 1))
    jitter = jitter_fn(0.0, 0.25 * exponential)
    return min(exponential + jitter, settings.max_retry_after_seconds)


def _parse_script_json(stdout: str, stderr: str, returncode: int, attempt: int) -> dict[str, Any]:
    text = (stdout or "").strip()
    if not text:
        raise ProvisioningError(
            message=f"PowerShell produced empty stdout (exit={returncode}): {(stderr or '').strip()}",
            code="PowerShellEmptyOutput",
            status_code=502,
            is_transient=False,
            attempts=attempt,
        )
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProvisioningError(
            message=f"PowerShell produced invalid JSON: {exc}",
            code="PowerShellInvalidJson",
            status_code=502,
            is_transient=False,
            attempts=attempt,
        ) from exc

    if not isinstance(parsed, dict):
        raise ProvisioningError(
            message="PowerShell JSON output must be an object.",
            code="PowerShellInvalidPayload",
            status_code=502,
            is_transient=False,
            attempts=attempt,
        )
    return parsed


def run_joiner_script(
    payload: JoinerCreateRequest,
    settings: Settings,
    joiner_id: str,
    subprocess_run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sleep_fn: Callable[[float], None] = time.sleep,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> ProvisioningOutcome:
    """Execute New-Joiner.ps1 safely with retries only on transient errors.

    Respects Microsoft Graph Retry-After delays on HTTP 429/503 responses.
    """
    cmd = build_powershell_args(payload, settings)
    env = os.environ.copy()
    env["MOCK_MODE"] = "true" if settings.mock_mode else "false"

    max_attempts = max(1, settings.max_retries + 1)
    last_error: ProvisioningError | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            completed = subprocess_run(
                cmd,
                capture_output=True,
                text=True,
                timeout=settings.ps_timeout_seconds,
                shell=False,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired:
            last_error = ProvisioningError(
                message=f"PowerShell script timed out after {settings.ps_timeout_seconds}s.",
                code="PowerShellTimeout",
                status_code=504,
                is_transient=True,
                attempts=attempt,
            )
        except OSError as exc:
            raise ProvisioningError(
                message=f"Failed to launch PowerShell executable '{settings.pwsh_path}': {exc}",
                code="PowerShellLaunchError",
                status_code=500,
                is_transient=False,
                attempts=attempt,
            ) from exc
        else:
            parsed = _parse_script_json(
                completed.stdout,
                completed.stderr,
                completed.returncode,
                attempt,
            )
            if completed.returncode == 0 and parsed.get("success") is True:
                return ProvisioningOutcome(raw_result=parsed, attempts=attempt)

            err = parsed.get("error") or {}
            last_error = ProvisioningError(
                message=str(err.get("message") or "Onboarding script returned an error."),
                code=str(err.get("code") or "ScriptFailure"),
                status_code=int(err.get("statusCode") or 500),
                is_transient=bool(err.get("isTransient", False)),
                attempts=attempt,
                retry_after_seconds=(
                    int(err["retryAfterSeconds"])
                    if err.get("retryAfterSeconds") is not None
                    else None
                ),
            )

        if not last_error.is_transient:
            logger.warning(
                "Permanent onboarding error; skipping retries",
                extra={
                    "joiner_id": joiner_id,
                    "attempt": attempt,
                    "error_code": last_error.code,
                    "status_code": last_error.status_code,
                },
            )
            raise last_error

        if attempt >= max_attempts:
            logger.error(
                "Transient onboarding retries exhausted",
                extra={
                    "joiner_id": joiner_id,
                    "attempt": attempt,
                    "error_code": last_error.code,
                    "status_code": last_error.status_code,
                },
            )
            raise last_error

        wait_seconds = _compute_wait_seconds(
            attempt=attempt,
            retry_after_seconds=last_error.retry_after_seconds,
            settings=settings,
            jitter_fn=jitter_fn,
        )
        logger.warning(
            "Transient onboarding error; backing off before retry",
            extra={
                "joiner_id": joiner_id,
                "attempt": attempt,
                "error_code": last_error.code,
                "status_code": last_error.status_code,
                "retry_after_seconds": last_error.retry_after_seconds,
                "wait_seconds": round(wait_seconds, 3),
            },
        )
        sleep_fn(wait_seconds)

    assert last_error is not None
    raise last_error
