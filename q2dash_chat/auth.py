"""Viewer-scoped Connect and Databricks credentials.

Production uses Posit Connect integrations only:
- Databricks Viewer OAuth integration for q2dash data/LLM/storage access.
- Connect API Visitor API Key integration for publishing as the viewer.

There is deliberately no service-account fallback in production; missing
integrations or permissions fail early with a clear error.
"""
from __future__ import annotations

from typing import Any, Protocol

from .config import Config
from .identity import AuthError, user_session_token


class DatabricksTokenProvider(Protocol):
    def token(self, headers: dict[str, str] | None, session_token: str | None = None) -> str: ...


class StaticDatabricksTokenProvider:
    """Development/testing provider; requires an explicit local token."""

    def __init__(self, token: str) -> None:
        self._token = token

    def token(self, headers: dict[str, str] | None, session_token: str | None = None) -> str:
        if not self._token:
            raise AuthError("local development Databricks token is not configured")
        return self._token


class ConnectDatabricksTokenProvider:
    """Exchanges the Connect viewer session token for a Databricks token."""

    def __init__(self, config: Config) -> None:
        self.config = config

    def token(self, headers: dict[str, str] | None, session_token: str | None = None) -> str:
        if not self.config.is_connect and self.config.dev_databricks_token:
            return self.config.dev_databricks_token
        token = session_token or user_session_token(headers)
        if not token:
            raise AuthError(
                "missing Posit-Connect-User-Session-Token; the Databricks Viewer OAuth "
                "integration only works for interactive, logged-in Connect visitors"
            )
        try:
            from posit import connect  # type: ignore
        except ImportError as exc:  # pragma: no cover - dependency present on Connect
            raise AuthError("the `posit-sdk` Python package is required for Connect integrations") from exc
        try:
            client = connect.Client()
            credentials = client.oauth.get_credentials(token, audience=self.config.databricks_audience)
            access = credentials.get("access_token")
        except Exception as exc:
            raise AuthError(f"could not obtain Databricks OAuth token from Connect: {exc}") from exc
        if not access:
            raise AuthError("Connect did not return a Databricks access token")
        return str(access)


class ConnectClientProvider(Protocol):
    def client(self, headers: dict[str, str] | None, session_token: str | None = None) -> Any: ...


class VisitorConnectClientProvider:
    """Creates a Posit SDK Connect client acting as the current viewer."""

    def __init__(self, config: Config) -> None:
        self.config = config

    def client(self, headers: dict[str, str] | None, session_token: str | None = None) -> Any:
        token = session_token or user_session_token(headers)
        if not token:
            if not self.config.is_connect and self.config.dev_connect_api_key:
                try:
                    from posit import connect  # type: ignore
                except ImportError as exc:
                    raise AuthError("the `posit-sdk` Python package is required for Connect publishing") from exc
                return connect.Client(server=self.config.connect_server, api_key=self.config.dev_connect_api_key)
            raise AuthError(
                "missing Posit-Connect-User-Session-Token; publishing requires the Connect API "
                "Visitor API Key integration on an interactive Connect app"
            )
        try:
            from posit import connect  # type: ignore
        except ImportError as exc:  # pragma: no cover
            raise AuthError("the `posit-sdk` Python package is required for Connect publishing") from exc
        try:
            client = connect.Client(server=self.config.connect_server) if self.config.connect_server else connect.Client()
            return client.with_user_session_token(token, audience=self.config.connect_audience)
        except Exception as exc:
            raise AuthError(f"could not create visitor-scoped Connect client: {exc}") from exc
