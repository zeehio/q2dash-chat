"""SQLAlchemy Inspector-based catalog client for arbitrary SQL databases."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine, make_url

from .catalog import CatalogError
from .profiling import profile_table as build_profile

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$-]*$")


def _strip_identifier(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("`", '"'):
        return value[1:-1]
    return value.replace("`", "").replace('"', "")


def split_table_name(full_name: str) -> tuple[str | None, str | None, str]:
    parts = [_strip_identifier(p) for p in str(full_name).strip().split(".") if p.strip()]
    if len(parts) not in (1, 2, 3) or any(not _IDENT.match(part) for part in parts):
        raise CatalogError(f"invalid table name {full_name!r}")
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return None, parts[0], parts[1]
    return None, None, parts[0]


class SqlAlchemyCatalogClient:
    """Implements the CatalogClient protocol using SQLAlchemy Inspector."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._engine: Engine = create_engine(url, future=True)
        self._inspector = inspect(self._engine)
        self.backend = self._engine.dialect.name.lower()
        try:
            self.database = make_url(url).database
        except Exception:
            self.database = None

    def close(self) -> None:
        self._engine.dispose()

    def list_catalogs(self) -> list[str]:
        if self.backend == "sqlite":
            return ["main"]
        return [str(self.database or "default")]

    def list_schemas(self, catalog: str) -> list[str]:
        if self.backend == "sqlite":
            return ["main"]
        schemas = [s for s in self._inspector.get_schema_names() if s]
        return sorted(set(schemas)) or ["main"]

    def list_tables(self, catalog: str, schema: str) -> list[str]:
        schema_arg = None if self.backend == "sqlite" and schema == "main" else schema
        if self.backend == "sqlite" and schema_arg is None:
            schema_arg = "main"
        tables: set[str] = set()
        try:
            tables.update(self._inspector.get_table_names(schema=schema_arg))
        except Exception:
            pass
        try:
            tables.update(self._inspector.get_view_names(schema=schema_arg))
        except Exception:
            pass
        return sorted(tables)

    def describe_table(self, full_name: str, detailed: bool = False) -> dict[str, Any]:
        catalog, schema, table = split_table_name(full_name)
        if self.backend == "sqlite":
            catalog, schema = "main", "main"
            lookup_schema = "main"
        else:
            lookup_schema = schema
            catalog = catalog or self.database or "default"
            schema = schema or "main"
        try:
            columns_raw = self._inspector.get_columns(table, schema=lookup_schema)
        except Exception as exc:
            raise CatalogError(f"cannot describe table {full_name!r}: {exc}") from exc
        columns = []
        for col in columns_raw:
            entry: dict[str, Any] = {"name": col.get("name", ""), "type": str(col.get("type", ""))}
            if detailed:
                entry.update(
                    {
                        "nullable": col.get("nullable"),
                        "default": str(col["default"]) if col.get("default") is not None else None,
                        "comment": col.get("comment"),
                        "primary_key": bool(col.get("primary_key", False)),
                    }
                )
            columns.append(entry)
        normalized_full = f"{catalog}.{schema}.{table}" if self.backend != "sqlite" else f"main.main.{table}"
        result: dict[str, Any] = {
            "catalog": catalog,
            "schema": schema,
            "table": table,
            "full_name": normalized_full,
            "columns": columns,
        }
        if detailed:
            comment = None
            try:
                table_comment = self._inspector.get_table_comment(table, schema=lookup_schema)
                comment = (table_comment or {}).get("text")
            except Exception:
                comment = None
            result.update(
                {
                    "description": comment,
                    "table_type": "table",
                    "properties": {},
                }
            )
        return result

    def profile_table(
        self,
        full_name: str,
        columns: list[str] | None = None,
        top_n: int = 20,
    ) -> dict[str, Any]:
        _catalog, schema, table = split_table_name(full_name)
        lookup_schema = "main" if self.backend == "sqlite" else schema
        quote = self._engine.dialect.identifier_preparer.quote
        table_sql = quote(table)
        if lookup_schema:
            table_sql = f"{quote(lookup_schema)}.{table_sql}"
        try:
            raw_columns = self._inspector.get_columns(table, schema=lookup_schema)
        except Exception as exc:
            raise CatalogError(f"cannot profile table {full_name!r}: {exc}") from exc
        all_columns = [
            {"name": str(col.get("name", "")), "type": str(col.get("type", ""))}
            for col in raw_columns
        ]

        def query(sql: str) -> list[dict[str, Any]]:
            with self._engine.connect() as conn:
                return [dict(row) for row in conn.execute(text(sql)).mappings().all()]

        if self.backend in ("mysql", "mariadb"):
            length_expr = lambda quoted: f"CHAR_LENGTH(CAST({quoted} AS CHAR))"
        else:
            length_expr = lambda quoted: f"LENGTH(CAST({quoted} AS TEXT))"
        try:
            result = build_profile(
                query=query,
                table_sql=table_sql,
                all_columns=all_columns,
                quote_ident=quote,
                length_expr=length_expr,
                columns=columns,
                top_n=top_n,
            )
        except CatalogError:
            raise
        except Exception as exc:
            raise CatalogError(f"could not profile table {full_name!r}: {exc}") from exc
        result["table"] = f"main.main.{table}" if self.backend == "sqlite" else full_name
        return result
