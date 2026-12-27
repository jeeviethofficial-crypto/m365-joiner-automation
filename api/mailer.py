"""Jinja2 welcome email renderer (never includes passwords or secrets)."""

from __future__ import annotations

from pathlib import Path
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from api.models import JoinerCreateRequest


def render_welcome_email(
    templates_dir: Path,
    payload: JoinerCreateRequest,
    group_name: str,
) -> str:
    """Render templates/welcome.html.j2 with HTML autoescaping enabled."""
    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(enabled_extensions=("html", "xml", "j2"), default=True),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template("welcome.html.j2")
    return template.render(
        first_name=payload.first_name,
        last_name=payload.last_name,
        user_principal_name=payload.user_principal_name,
        department=payload.department,
        group_name=group_name,
        license_sku=payload.license_sku,
        requested_by=payload.requested_by,
    )
