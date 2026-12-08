"""Database engine factory."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine


def make_engine(url: str) -> Engine:
    """Create an engine with connection health checks.

    Statement timeouts are set per database role (`docker/db/init-roles.sh`), so the
    web role (15 s) and the worker role (120 s) keep their own limits.
    """
    return create_engine(
        url,
        pool_pre_ping=True,
        hide_parameters=True,  # SQL errors in logs must not carry questions or document text
    )
