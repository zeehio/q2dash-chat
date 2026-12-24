"""Dashboard data-source credential expansion and catalog construction."""
from __future__ import annotations

import os
import re
from typing import Any, Mapping

from sqlalchemy.engine import make_url
import sqlglot

from .auth import AuthError
from .catalog import CatalogService
from .config import Config, ConfigError, DataSourceConfig
from .databricks import SdkCatalogClient
from .sqlcatalog import SqlAlchemyCatalogClient

_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_BACKEND_TO_DIALECT = {
    "postgresql": "postgres",
    "postgres": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "sqlite": "sqlite",
    "mssql": "tsql",
    "snowflake": "snowflake",
    "bigquery": "bigquery",
    "duckdb": "duckdb",
    "oracle": "oracle",
    "redshift": "redshift",
}


def expand_env_placeholders(text: str, environ: Mapping[str, str] | None = None) -> tuple[str, dict[str, str]]:
    env = os.environ if environ is None else environ
    values: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in env or env[name] == "":
            raise ConfigError(f"environment variable {name!r} referenced by a data source is not set")
        value = str(env[name])
        values.setdefault(name, value)
        return value

    return _PLACEHOLDER.sub(replace, text), values


# Parameters ggsql consumes itself; they must not be forwarded to SQLAlchemy.
_GGSQL_ONLY_QUERY_KEYS = {
    "cache",
    "cache_ttl",
    "cache_max_bytes",
    "cache_disabled",
    "reader",
    "dialect",
}
_DERIVABLE_SQLALCHEMY_SCHEMES = {
    "sqlite": "sqlite",
    "postgres": "postgresql",
    "postgresql": "postgresql",
    "mysql": "mysql",
    "mariadb": "mariadb",
}


def derive_sqlalchemy_uri(ggsql_uri: str) -> str | None:
    """Derive a SQLAlchemy URL from a ggsql connection URI when it is lossless.

    Supports SQLite, PostgreSQL and MySQL/MariaDB URIs. ggsql-only query
    parameters (``cache``, ``reader``, ``dialect``, ``stmt.*``, ...) are
    stripped. Returns ``None`` for other schemes, cache-prefixed schemes
    (``duckdb+postgres://...``) and malformed URIs, in which case the source
    needs an explicit ``sqlalchemy_uri`` override.
    """
    uri = ggsql_uri.strip()
    if "://" not in uri:
        return None
    scheme, rest = uri.split("://", 1)
    scheme = scheme.lower()
    if "+" in scheme:
        return None
    backend = _DERIVABLE_SQLALCHEMY_SCHEMES.get(scheme)
    if backend is None:
        return None
    body, _, query = rest.partition("?")
    kept_params = []
    for part in query.split("&"):
        if not part:
            continue
        key = part.split("=", 1)[0].strip().lower()
        if key in _GGSQL_ONLY_QUERY_KEYS or key.startswith("stmt."):
            continue
        kept_params.append(part)
    if scheme == "sqlite":
        if not body:
            return None
        if body in (":memory:", "memory"):
            derived = "sqlite:///:memory:"
        else:
            # ggsql treats everything after sqlite:// as the file path; SQLAlchemy
            # needs one extra slash to mark an absolute path.
            path = "/" + body.lstrip("/") if body.startswith("/") else body
            derived = "sqlite:///" + path
    else:
        derived = f"{backend}://{body}"
    if kept_params:
        derived += "?" + "&".join(kept_params)
    return derived


def sqlalchemy_uri_template(source: DataSourceConfig) -> str | None:
    """Explicit sqlalchemy_uri override, or the URL derived from ggsql_uri."""
    if source.is_databricks_viewer:
        return None
    if source.sqlalchemy_uri:
        return source.sqlalchemy_uri
    return derive_sqlalchemy_uri(source.ggsql_uri)


def source_credentials(
    source: DataSourceConfig,
    viewer_token: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Resolve the in-memory credential map for a source (never persisted)."""
    if source.is_databricks_viewer:
        if not viewer_token:
            raise AuthError(
                f"data source {source.name!r} uses auth=connect_databricks_viewer and needs a Connect Databricks viewer token"
            )
        return {"DATABRICKS_TOKEN": viewer_token}
    credentials: dict[str, str] = {}
    for text in (source.ggsql_uri, source.sqlalchemy_uri or ""):
        if text:
            _, values = expand_env_placeholders(text, environ)
            credentials.update(values)
    return credentials


def expanded_sqlalchemy_url(source: DataSourceConfig, environ: Mapping[str, str] | None = None) -> str:
    if source.is_databricks_viewer:
        raise ConfigError(f"data source {source.name!r} is a Connect Databricks viewer source, not a SQLAlchemy source")
    if source.sqlalchemy_uri:
        expanded, _ = expand_env_placeholders(source.sqlalchemy_uri, environ)
        return expanded
    # Expand first, then derive: whether the SQLite path is absolute depends on
    # the expanded placeholder value, not on the template text.
    expanded_ggsql, _ = expand_env_placeholders(source.ggsql_uri, environ)
    derived = derive_sqlalchemy_uri(expanded_ggsql)
    if derived is None:
        raise ConfigError(
            f"data source {source.name!r} needs an explicit sqlalchemy_uri; "
            f"cannot derive a SQLAlchemy URL from ggsql_uri {source.ggsql_uri!r}"
        )
    return derived


def source_dialect(source: DataSourceConfig) -> str:
    """Best-effort SQL dialect name used in the assistant context."""
    template = sqlalchemy_uri_template(source) or source.ggsql_uri
    try:
        url = make_url(_PLACEHOLDER.sub("x", template))
        backend = url.get_backend_name().lower()
    except Exception:
        scheme = template.split("://", 1)[0].lower()
        backend = scheme.split("+", 1)[-1]
    dialect = _BACKEND_TO_DIALECT.get(backend, backend)
    try:
        sqlglot.Dialect.get_or_raise(dialect)
    except Exception:
        return backend
    return dialect


def make_catalog_service(
    config: Config,
    source: DataSourceConfig,
    viewer_token: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> CatalogService:
    if source.is_databricks_viewer:
        if not viewer_token:
            raise AuthError(
                f"data source {source.name!r} needs a Databricks viewer token; ensure Q2DASH_AUTH=connect"
            )
        return CatalogService(SdkCatalogClient(config, viewer_token))
    url = expanded_sqlalchemy_url(source, environ)
    return CatalogService(SqlAlchemyCatalogClient(url))
