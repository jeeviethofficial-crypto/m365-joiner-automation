"""SQLite persistence for joiner onboarding records and audit logs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from api.models import ActionSummary, AuditEvent, JoinerCreateRequest, JoinerResponse


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


class AuditRepository:
    """Stores joiner onboarding state and immutable audit events in SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS joiners (
                    id TEXT PRIMARY KEY,
                    first_name TEXT NOT NULL,
                    last_name TEXT NOT NULL,
                    user_principal_name TEXT NOT NULL,
                    department TEXT NOT NULL,
                    group_name TEXT NOT NULL,
                    license_sku TEXT,
                    requested_by TEXT NOT NULL,
                    status TEXT NOT NULL,
                    mock_mode INTEGER NOT NULL,
                    what_if INTEGER NOT NULL,
                    user_id TEXT,
                    actions_json TEXT,
                    error_json TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    welcome_email_html TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    joiner_id TEXT NOT NULL,
                    who TEXT NOT NULL,
                    what TEXT NOT NULL,
                    when_ts TEXT NOT NULL,
                    result TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    FOREIGN KEY (joiner_id) REFERENCES joiners(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_audit_joiner_id ON audit_logs(joiner_id);
                """
            )

    def create_joiner(
        self,
        joiner_id: str,
        payload: JoinerCreateRequest,
        mock_mode: bool,
    ) -> None:
        now = utc_now_iso()
        group_name = f"Dept-{payload.department}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO joiners (
                    id, first_name, last_name, user_principal_name, department,
                    group_name, license_sku, requested_by, status, mock_mode,
                    what_if, attempts, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    joiner_id,
                    payload.first_name,
                    payload.last_name,
                    payload.user_principal_name,
                    payload.department,
                    group_name,
                    payload.license_sku,
                    payload.requested_by,
                    "pending",
                    1 if mock_mode else 0,
                    1 if payload.what_if else 0,
                    0,
                    now,
                    now,
                ),
            )

    def update_joiner_result(
        self,
        joiner_id: str,
        status: str,
        attempts: int,
        user_id: str | None = None,
        actions: dict[str, str] | None = None,
        error: dict[str, Any] | None = None,
        welcome_email_html: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE joiners
                SET status = ?,
                    attempts = ?,
                    user_id = ?,
                    actions_json = ?,
                    error_json = ?,
                    welcome_email_html = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    attempts,
                    user_id,
                    json.dumps(actions) if actions is not None else None,
                    json.dumps(error) if error is not None else None,
                    welcome_email_html,
                    now,
                    joiner_id,
                ),
            )

    def append_audit_log(
        self,
        joiner_id: str,
        who: str,
        what: str,
        result: str,
        details: dict[str, Any] | None = None,
        when_ts: str | None = None,
    ) -> None:
        timestamp = when_ts or utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (joiner_id, who, what, when_ts, result, details_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    joiner_id,
                    who,
                    what,
                    timestamp,
                    result,
                    json.dumps(details or {}),
                ),
            )

    def get_joiner(self, joiner_id: str) -> JoinerResponse | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM joiners WHERE id = ?",
                (joiner_id,),
            ).fetchone()
            if row is None:
                return None

            audit_rows = conn.execute(
                "SELECT id, joiner_id, who, what, when_ts, result, details_json "
                "FROM audit_logs WHERE joiner_id = ? ORDER BY id ASC",
                (joiner_id,),
            ).fetchall()

        actions = None
        if row["actions_json"]:
            actions = ActionSummary(**json.loads(row["actions_json"]))

        error = json.loads(row["error_json"]) if row["error_json"] else None

        audit_events = [
            AuditEvent(
                id=a["id"],
                joiner_id=a["joiner_id"],
                who=a["who"],
                what=a["what"],
                when=a["when_ts"],
                result=a["result"],
                details=json.loads(a["details_json"]),
            )
            for a in audit_rows
        ]

        return JoinerResponse(
            id=row["id"],
            status=row["status"],
            mock_mode=bool(row["mock_mode"]),
            what_if=bool(row["what_if"]),
            user_principal_name=row["user_principal_name"],
            user_id=row["user_id"],
            department=row["department"],
            group_name=row["group_name"],
            license_sku=row["license_sku"],
            actions=actions,
            requested_by=row["requested_by"],
            attempts=row["attempts"],
            welcome_email_html=row["welcome_email_html"],
            error=error,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            audit_logs=audit_events,
        )
