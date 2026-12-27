"""FastAPI application for JoinerLeaver onboarding automation."""

from __future__ import annotations

import time
import uuid
from typing import Callable

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status

from api.auth import extract_api_key, verify_api_key
from api.config import Settings, get_settings
from api.db import AuditRepository
from api.logging_config import configure_logging
from api.mailer import render_welcome_email
from api.models import JoinerCreateRequest, JoinerResponse
from api.ps_runner import ProvisioningError, ProvisioningOutcome, run_joiner_script


def _map_error_to_http_status(err: ProvisioningError) -> int:
    if err.status_code in {400, 404, 409, 429}:
        return err.status_code
    if err.status_code in {500, 502, 503, 504}:
        return err.status_code if err.is_transient else status.HTTP_502_BAD_GATEWAY
    if err.status_code in {401, 403}:
        # Upstream Graph authorization errors surface as 502 Bad Gateway
        # to distinguish them from client API-key authentication failures.
        return status.HTTP_502_BAD_GATEWAY
    return status.HTTP_502_BAD_GATEWAY


def create_app(
    settings_provider: Callable[[], Settings] = get_settings,
    runner_fn: Callable[..., ProvisioningOutcome] = run_joiner_script,
) -> FastAPI:
    """Create and configure a FastAPI application instance."""
    initial_settings = settings_provider()
    logger = configure_logging(initial_settings.log_level)

    app = FastAPI(
        title="JoinerLeaver API",
        version="0.1.0",
        description="Idempotent Microsoft 365 user onboarding service with SQLite audit logging.",
    )

    @app.middleware("http")
    async def request_logging_middleware(request: Request, call_next):
        request_id = str(uuid.uuid4())
        request.state.request_id = request_id
        start = time.perf_counter()
        response: Response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "HTTP request processed",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response

    def get_current_settings() -> Settings:
        return settings_provider()

    def get_repo(settings: Settings = Depends(get_current_settings)) -> AuditRepository:
        return AuditRepository(settings.db_path)

    def require_auth(
        header_value: str | None = Depends(extract_api_key),
        settings: Settings = Depends(get_current_settings),
    ) -> str:
        return verify_api_key(header_value, settings)

    @app.get("/health")
    def health(settings: Settings = Depends(get_current_settings)) -> dict[str, object]:
        return {
            "status": "ok",
            "mock_mode": settings.mock_mode,
        }

    @app.post(
        "/joiners",
        response_model=JoinerResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def create_joiner(
        payload: JoinerCreateRequest,
        request: Request,
        response: Response,
        _actor: str = Depends(require_auth),
        settings: Settings = Depends(get_current_settings),
        repo: AuditRepository = Depends(get_repo),
    ) -> JoinerResponse:
        joiner_id = str(uuid.uuid4())
        request_id = getattr(request.state, "request_id", "unknown")

        repo.create_joiner(joiner_id=joiner_id, payload=payload, mock_mode=settings.mock_mode)
        repo.append_audit_log(
            joiner_id=joiner_id,
            who=payload.requested_by,
            what="joiner_onboarding_requested",
            result="pending",
            details={
                "request_id": request_id,
                "target_upn": payload.user_principal_name,
                "department": payload.department,
                "license_sku": payload.license_sku,
                "what_if": payload.what_if,
                "mock_mode": settings.mock_mode,
            },
        )

        try:
            outcome = runner_fn(payload=payload, settings=settings, joiner_id=joiner_id)
        except ProvisioningError as exc:
            error_payload = exc.to_dict()
            repo.update_joiner_result(
                joiner_id=joiner_id,
                status="failed",
                attempts=exc.attempts,
                error=error_payload,
            )
            repo.append_audit_log(
                joiner_id=joiner_id,
                who=payload.requested_by,
                what="joiner_onboarding_executed",
                result="failed",
                details={"request_id": request_id, "error": error_payload},
            )
            logger.error(
                "Joiner onboarding failed",
                extra={
                    "request_id": request_id,
                    "joiner_id": joiner_id,
                    "who": payload.requested_by,
                    "what": "joiner_onboarding_executed",
                    "status": "failed",
                    "error_code": exc.code,
                },
            )
            raise HTTPException(
                status_code=_map_error_to_http_status(exc),
                detail={
                    "joiner_id": joiner_id,
                    "error": error_payload,
                },
            ) from exc

        raw = outcome.raw_result
        final_status = "dry_run" if payload.what_if else "completed"
        actions = raw.get("actions") or {}
        user_id = raw.get("userId")
        group_name = raw.get("groupName") or f"Dept-{payload.department}"
        welcome_html = render_welcome_email(
            templates_dir=settings.templates_dir,
            payload=payload,
            group_name=group_name,
        )

        repo.update_joiner_result(
            joiner_id=joiner_id,
            status=final_status,
            attempts=outcome.attempts,
            user_id=user_id,
            actions=actions,
            welcome_email_html=welcome_html,
        )
        repo.append_audit_log(
            joiner_id=joiner_id,
            who=payload.requested_by,
            what="joiner_onboarding_executed",
            result=final_status,
            details={
                "request_id": request_id,
                "user_id": user_id,
                "actions": actions,
                "attempts": outcome.attempts,
                "welcome_email_rendered": True,
            },
        )
        logger.info(
            "Joiner onboarding succeeded",
            extra={
                "request_id": request_id,
                "joiner_id": joiner_id,
                "who": payload.requested_by,
                "what": "joiner_onboarding_executed",
                "status": final_status,
                "attempts": outcome.attempts,
            },
        )

        if payload.what_if:
            response.status_code = status.HTTP_200_OK

        stored = repo.get_joiner(joiner_id)
        assert stored is not None
        return stored

    @app.get("/joiners/{joiner_id}", response_model=JoinerResponse)
    def get_joiner(
        joiner_id: str,
        _actor: str = Depends(require_auth),
        repo: AuditRepository = Depends(get_repo),
    ) -> JoinerResponse:
        record = repo.get_joiner(joiner_id)
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Joiner record '{joiner_id}' was not found.",
            )
        return record

    return app


app = create_app()
