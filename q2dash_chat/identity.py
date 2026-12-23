"""Viewer identity and Connect integration helpers."""
from __future__ import annotations

from typing import Mapping


class IdentityError(RuntimeError):
    """Raised when the authenticated viewer cannot be determined."""


class AuthError(RuntimeError):
    """Raised when a required Connect/Databricks credential is unavailable."""


def header(headers: Mapping[str, str] | None, name: str) -> str | None:
    if not headers:
        return None
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted and value is not None:
            text = str(value).strip()
            if text:
                return text
    return None


def current_user(headers: Mapping[str, str] | None, *, user_header: str = "X-Forwarded-User", dev_user: str | None = None) -> str:
    user = header(headers, user_header) or header(headers, "REMOTE_USER") or header(headers, "Remote-User")
    if not user and dev_user:
        user = dev_user
    if not user:
        raise IdentityError(f"no authenticated user found in {user_header!r} or REMOTE_USER")
    return user


def user_session_token(headers: Mapping[str, str] | None) -> str | None:
    return header(headers, "Posit-Connect-User-Session-Token")
