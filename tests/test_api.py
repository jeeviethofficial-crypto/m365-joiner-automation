"""Stage 2 test suite for the JoinerLeaver FastAPI service."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.config import Settings, get_settings
from api.logging_config import JsonLogFormatter
from api.mailer import render_welcome_email
from api.main import create_app
from api.models import JoinerCreateRequest
from api.ps_runner import ProvisioningError, run_joiner_script


TEST_API_KEY = "test-only-api-key-not-a-real-secret"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    pwsh_bin = shutil.which("pwsh") or "/opt/homebrew/bin/pwsh"
    base = Settings(
        mock_mode=True,
        api_key=TEST_API_KEY,
        db_path=tmp_path / "joiner_leaver.db",
        mock_state_path=tmp_path / "mock_state.json",
        pwsh_path=pwsh_bin,
        script_path=REPO_ROOT / "scripts" / "New-Joiner.ps1",
        templates_dir=REPO_ROOT / "templates",
        log_level="INFO",
        max_retries=2,
        base_backoff_seconds=0.5,
        max_retry_after_seconds=30.0,
        ps_timeout_seconds=30.0,
    )
    return Settings(**{**base.__dict__, **overrides})


def _sample_payload(**overrides: Any) -> dict[str, Any]:
    data = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "user_principal_name": "ada.lovelace@contoso.example",
        "department": "Engineering",
        "license_sku": "M365_E3_MOCK",
        "requested_by": "manager.jane@contoso.example",
        "what_if": False,
    }
    data.update(overrides)
    return data


def test_mock_mode_defaults_to_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOCK_MODE", raising=False)
    assert get_settings().mock_mode is True

    monkeypatch.setenv("MOCK_MODE", "")
    assert get_settings().mock_mode is True

    monkeypatch.setenv("MOCK_MODE", "false")
    assert get_settings().mock_mode is False


def test_api_key_authentication(tmp_path: Path) -> None:
    app = create_app(settings_provider=lambda: _make_settings(tmp_path))
    client = TestClient(app)

    # Missing header -> 401
    res_missing = client.post("/joiners", json=_sample_payload())
    assert res_missing.status_code == 401

    # Wrong key -> 403
    res_wrong = client.post(
        "/joiners",
        json=_sample_payload(),
        headers={"X-API-Key": "wrong-key"},
    )
    assert res_wrong.status_code == 403

    # Unconfigured server key -> 503 fail closed
    unconfigured_app = create_app(settings_provider=lambda: _make_settings(tmp_path, api_key=""))
    unconfigured_client = TestClient(unconfigured_app)
    res_unconfigured = unconfigured_client.post(
        "/joiners",
        json=_sample_payload(),
        headers={"X-API-Key": "anything"},
    )
    assert res_unconfigured.status_code == 503


def test_input_validation_rejects_bad_data(tmp_path: Path) -> None:
    app = create_app(settings_provider=lambda: _make_settings(tmp_path))
    client = TestClient(app)
    headers = {"X-API-Key": TEST_API_KEY}

    # Bad UPN
    res_upn = client.post(
        "/joiners",
        json=_sample_payload(user_principal_name="not-an-email"),
        headers=headers,
    )
    assert res_upn.status_code == 422

    # Disallowed shell characters in name
    res_name = client.post(
        "/joiners",
        json=_sample_payload(first_name="Ada; rm -rf /"),
        headers=headers,
    )
    assert res_name.status_code == 422

    # Unknown department
    res_dept = client.post(
        "/joiners",
        json=_sample_payload(department="SpaceForce"),
        headers=headers,
    )
    assert res_dept.status_code == 422

    # Extra unknown field forbidden
    res_extra = client.post(
        "/joiners",
        json=_sample_payload(unexpected="value"),
        headers=headers,
    )
    assert res_extra.status_code == 422


def test_post_and_get_joiner_end_to_end_and_idempotent(tmp_path: Path) -> None:
    app = create_app(settings_provider=lambda: _make_settings(tmp_path))
    client = TestClient(app)
    headers = {"X-API-Key": TEST_API_KEY}

    # Dry-run first (what_if=True)
    dry_res = client.post(
        "/joiners",
        json=_sample_payload(what_if=True),
        headers=headers,
    )
    assert dry_res.status_code == 200
    dry_body = dry_res.json()
    assert dry_body["status"] == "dry_run"
    assert dry_body["what_if"] is True
    assert dry_body["actions"] == {
        "user": "would_create",
        "group": "would_add",
        "license": "would_assign",
    }

    # Real mock provisioning
    create_res = client.post("/joiners", json=_sample_payload(), headers=headers)
    assert create_res.status_code == 201
    created = create_res.json()
    joiner_id = created["id"]
    assert created["status"] == "completed"
    assert created["mock_mode"] is True
    assert created["user_id"] is not None
    assert created["actions"] == {
        "user": "created",
        "group": "added",
        "license": "assigned",
    }
    assert created["attempts"] == 1
    assert created["welcome_email_html"] is not None
    assert "Developer Portal" in created["welcome_email_html"]
    assert "Ada Lovelace" in created["welcome_email_html"]
    assert len(created["audit_logs"]) == 2
    assert created["audit_logs"][0]["who"] == "manager.jane@contoso.example"
    assert created["audit_logs"][0]["what"] == "joiner_onboarding_requested"
    assert created["audit_logs"][1]["what"] == "joiner_onboarding_executed"
    assert created["audit_logs"][1]["result"] == "completed"
    assert created["audit_logs"][1]["details"]["welcome_email_rendered"] is True

    # Second run for same person is idempotent
    second_res = client.post("/joiners", json=_sample_payload(), headers=headers)
    assert second_res.status_code == 201
    second_body = second_res.json()
    assert second_body["user_id"] == created["user_id"]
    assert second_body["actions"] == {
        "user": "already_exists",
        "group": "already_member",
        "license": "already_assigned",
    }

    # GET /joiners/{id} returns persisted record and audit logs
    get_res = client.get(f"/joiners/{joiner_id}", headers=headers)
    assert get_res.status_code == 200
    assert get_res.json()["id"] == joiner_id
    assert len(get_res.json()["audit_logs"]) == 2

    # Missing joiner returns 404
    missing_res = client.get("/joiners/non-existent-id", headers=headers)
    assert missing_res.status_code == 404


def test_ps_runner_uses_argument_list_never_shell(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    payload = JoinerCreateRequest(**_sample_payload())
    captured: dict[str, Any] = {}

    def fake_subprocess_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        stdout = json.dumps(
            {
                "success": True,
                "userId": "mock-user-123",
                "actions": {"user": "created", "group": "added", "license": "assigned"},
            }
        )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout, stderr="")

    outcome = run_joiner_script(
        payload=payload,
        settings=settings,
        joiner_id="j-1",
        subprocess_run=fake_subprocess_run,
    )

    assert isinstance(captured["cmd"], list)
    assert captured["kwargs"]["shell"] is False
    assert "-FirstName" in captured["cmd"]
    assert "Ada" in captured["cmd"]
    assert outcome.attempts == 1


def test_ps_runner_retries_transient_429_respecting_retry_after(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, max_retries=2)
    payload = JoinerCreateRequest(**_sample_payload())
    sleep_calls: list[float] = []
    call_count = 0

    def fake_subprocess_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            body = {
                "success": False,
                "error": {
                    "code": "GraphRateLimitExceeded",
                    "message": "Too many requests",
                    "statusCode": 429,
                    "retryAfterSeconds": 7,
                    "isTransient": True,
                },
            }
            return subprocess.CompletedProcess(args=cmd, returncode=1, stdout=json.dumps(body), stderr="")
        body = {
            "success": True,
            "userId": "mock-user-456",
            "actions": {"user": "created", "group": "added", "license": "assigned"},
        }
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=json.dumps(body), stderr="")

    outcome = run_joiner_script(
        payload=payload,
        settings=settings,
        joiner_id="j-429",
        subprocess_run=fake_subprocess_run,
        sleep_fn=sleep_calls.append,
    )

    assert call_count == 3
    assert outcome.attempts == 3
    assert sleep_calls == [7.0, 7.0]


def test_ps_runner_does_not_retry_permanent_error(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, max_retries=3)
    payload = JoinerCreateRequest(**_sample_payload())
    sleep_calls: list[float] = []
    call_count = 0

    def fake_subprocess_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal call_count
        call_count += 1
        body = {
            "success": False,
            "error": {
                "code": "LicenseSkuNotFound",
                "message": "Invalid SKU",
                "statusCode": 400,
                "retryAfterSeconds": None,
                "isTransient": False,
            },
        }
        return subprocess.CompletedProcess(args=cmd, returncode=1, stdout=json.dumps(body), stderr="")

    with pytest.raises(ProvisioningError) as exc_info:
        run_joiner_script(
            payload=payload,
            settings=settings,
            joiner_id="j-400",
            subprocess_run=fake_subprocess_run,
            sleep_fn=sleep_calls.append,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.is_transient is False
    assert call_count == 1
    assert sleep_calls == []


def test_failed_provisioning_persists_audit_record(tmp_path: Path) -> None:
    def failing_runner(**_kwargs: Any):
        raise ProvisioningError(
            message="Rate limit exhausted",
            code="GraphRateLimitExceeded",
            status_code=429,
            is_transient=True,
            attempts=3,
            retry_after_seconds=5,
        )

    app = create_app(
        settings_provider=lambda: _make_settings(tmp_path),
        runner_fn=failing_runner,
    )
    client = TestClient(app)
    headers = {"X-API-Key": TEST_API_KEY}

    res = client.post("/joiners", json=_sample_payload(), headers=headers)
    assert res.status_code == 429
    detail = res.json()["detail"]
    joiner_id = detail["joiner_id"]
    assert detail["error"]["attempts"] == 3

    stored = client.get(f"/joiners/{joiner_id}", headers=headers)
    assert stored.status_code == 200
    body = stored.json()
    assert body["status"] == "failed"
    assert body["attempts"] == 3
    assert body["audit_logs"][-1]["result"] == "failed"


def test_structured_logging_redacts_secrets() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="joiner_leaver",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Auth test",
        args=(),
        exc_info=None,
    )
    record.api_key = "super-secret-value"
    record.nested = {"client_secret": "another-secret", "department": "Engineering"}

    formatted = formatter.format(record)
    parsed = json.loads(formatted)
    assert parsed["api_key"] == "***REDACTED***"
    assert parsed["nested"]["client_secret"] == "***REDACTED***"
    assert parsed["nested"]["department"] == "Engineering"
    assert "super-secret-value" not in formatted
    assert "another-secret" not in formatted


@pytest.mark.parametrize(
    ("department", "expected_marker"),
    [
        ("Engineering", "#eng-onboarding"),
        ("Finance", "#finance-ops"),
        ("HR", "#people-ops"),
        ("Sales", "#sales-enablement"),
        ("Operations", "#ops-command"),
    ],
)
def test_welcome_email_varies_by_department(
    department: str,
    expected_marker: str,
) -> None:
    payload = JoinerCreateRequest(**_sample_payload(department=department, last_name="O'Connor"))
    html = render_welcome_email(
        templates_dir=REPO_ROOT / "templates",
        payload=payload,
        group_name=f"Dept-{department}",
    )

    assert expected_marker in html
    assert f"Dept-{department}" in html
    assert "O&#39;Connor" in html
    assert "never includes login credentials" in html.lower()
    # Ensure no template variable leaks a password
    template_source = (REPO_ROOT / "templates" / "welcome.html.j2").read_text(encoding="utf-8")
    assert "password" not in template_source.lower()

