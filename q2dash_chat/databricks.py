"""Viewer-scoped Databricks adapters (lazy imports of the Databricks SDK)."""
from __future__ import annotations

import io
import json
import re
from typing import Any, Protocol

from .config import Config
from .identity import AuthError


class CatalogClient(Protocol):
    def list_catalogs(self) -> list[str]: ...
    def list_schemas(self, catalog: str) -> list[str]: ...
    def list_tables(self, catalog: str, schema: str) -> list[str]: ...
    def describe_table(self, full_name: str, detailed: bool = False) -> dict[str, Any]: ...
    def profile_table(self, full_name: str, columns: list[str] | None = None, top_n: int = 20) -> dict[str, Any]: ...


def _workspace(config: Config, token: str) -> Any:
    try:
        from databricks.sdk import WorkspaceClient  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise AuthError("the `databricks-sdk` Python package is required for Databricks access") from exc
    return WorkspaceClient(host=config.databricks_host, token=token)


class SdkCatalogClient:
    """Lists Unity Catalog metadata using a viewer-scoped Databricks token."""

    def __init__(self, config: Config, token: str) -> None:
        self.config = config
        self.token = token
        self.client = _workspace(config, token)

    def list_catalogs(self) -> list[str]:
        return sorted(c.name for c in self.client.catalogs.list() if getattr(c, "name", None))

    def list_schemas(self, catalog: str) -> list[str]:
        return sorted(
            s.name for s in self.client.schemas.list(catalog_name=catalog) if getattr(s, "name", None)
        )

    def list_tables(self, catalog: str, schema: str) -> list[str]:
        return sorted(
            t.name
            for t in self.client.tables.list(catalog_name=catalog, schema_name=schema)
            if getattr(t, "name", None)
        )

    def describe_table(self, full_name: str, detailed: bool = False) -> dict[str, Any]:
        try:
            table = self.client.tables.get(full_name=full_name)
        except Exception as exc:
            raise AuthError(f"cannot describe table {full_name!r}: {exc}") from exc
        columns = []
        for column in getattr(table, "columns", None) or []:
            type_text = (
                getattr(column, "type_text", None)
                or getattr(column, "type_name", None)
                or ""
            )
            entry = {"name": getattr(column, "name", ""), "type": str(type_text)}
            if detailed:
                entry.update(
                    {
                        "nullable": getattr(column, "nullable", None),
                        "comment": getattr(column, "comment", None),
                        "partition": getattr(column, "partition_index", None) is not None,
                    }
                )
            columns.append(entry)
        result: dict[str, Any] = {
            "catalog": getattr(table, "catalog_name", None),
            "schema": getattr(table, "schema_name", None),
            "table": getattr(table, "name", None),
            "full_name": getattr(table, "full_name", None) or full_name,
            "columns": columns,
        }
        if detailed:
            result.update(
                {
                    "description": getattr(table, "comment", None),
                    "table_type": getattr(table, "table_type", None),
                    "properties": getattr(table, "properties", None) or {},
                }
            )
        return result

    def profile_table(
        self,
        full_name: str,
        columns: list[str] | None = None,
        top_n: int = 20,
    ) -> dict[str, Any]:
        from .profiling import profile_table as build_profile

        parts = [part.strip().strip("`") for part in str(full_name).strip().split(".") if part.strip()]
        ident = re.compile(r"^[A-Za-z_][A-Za-z0-9_$-]*$")
        if len(parts) != 3 or any(not ident.match(part) for part in parts):
            raise ValueError("Databricks table profiling requires catalog.schema.table")
        if not self.config.databricks_warehouse_id:
            raise AuthError("Q2DASH_DATABRICKS_WAREHOUSE_ID (or DATABRICKS_WAREHOUSE_ID) is required to profile Databricks tables")
        table = self.describe_table(full_name, detailed=False)
        all_columns = [{"name": str(col.get("name", "")), "type": str(col.get("type", ""))} for col in table.get("columns", [])]
        client = SdkSqlClient(self.config, self.token)
        table_sql = ".".join(f"`{part}`" for part in parts)

        def query(sql: str) -> list[dict[str, Any]]:
            return client.query(sql)

        result = build_profile(
            query=query,
            table_sql=table_sql,
            all_columns=all_columns,
            quote_ident=lambda name: f"`{name.replace('`', '``')}`",
            length_expr=lambda quoted: f"LENGTH({quoted})",
            columns=columns,
            top_n=top_n,
        )
        result["table"] = full_name
        return result


class SdkVolumeClient:
    """Databricks Files API adapter (upload/download/list/delete; no append)."""

    def __init__(self, config: Config, token: str) -> None:
        self.client = _workspace(config, token)

    def make_directory(self, path: str) -> None:
        try:
            self.client.files.create_directory(path)
        except Exception:
            # Existing directories may surface as an error; existence is checked
            # by the caller where it matters.
            pass

    def write_text(self, path: str, text: str, overwrite: bool = True) -> None:
        self.write_bytes(path, text.encode("utf-8"), overwrite=overwrite)

    def read_text(self, path: str) -> str:
        return self.read_bytes(path).decode("utf-8")

    def write_bytes(self, path: str, data: bytes, overwrite: bool = True) -> None:
        self.client.files.upload(path, contents=io.BytesIO(data), overwrite=overwrite)

    def read_bytes(self, path: str) -> bytes:
        response = self.client.files.download(path)
        if hasattr(response, "contents"):
            response = response.contents
        if hasattr(response, "read"):
            data = response.read()
        else:
            data = response
        return bytes(data) if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8")

    def exists(self, path: str) -> bool:
        parent = path.rsplit("/", 1)[0] or "/"
        name = path.rsplit("/", 1)[-1]
        try:
            entries = self.client.files.list_directory(parent)
            for entry in entries:
                entry_path = getattr(entry, "path", None)
                if entry_path == path or (entry_path is None and getattr(entry, "name", None) == name):
                    return True
            return False
        except Exception:
            return False

    def delete(self, path: str) -> None:
        try:
            self.client.files.delete(path)
        except Exception:
            pass


class SdkSqlClient:
    """Statement Execution API adapter used for the workspace tables."""

    def __init__(self, config: Config, token: str, warehouse_id: str | None = None) -> None:
        self.client = _workspace(config, token)
        self.warehouse_id = warehouse_id or config.databricks_warehouse_id
        if not self.warehouse_id:
            raise AuthError("Q2DASH_DATABRICKS_WAREHOUSE_ID (or DATABRICKS_WAREHOUSE_ID) is required for workspace tables")

    def _run(self, sql: str, params: dict[str, Any] | None = None) -> Any:
        try:
            from databricks.sdk.service.sql import StatementParameterListItem  # type: ignore
        except Exception:  # pragma: no cover
            StatementParameterListItem = None  # type: ignore
        kwargs: dict[str, Any] = {
            "statement": sql,
            "warehouse_id": self.warehouse_id,
            "wait_timeout": "50s",
        }
        if params:
            kwargs["parameters"] = [
                StatementParameterListItem(name=name, value=None if value is None else (json.dumps(value) if isinstance(value, (list, dict, bool)) else str(value)))
                for name, value in params.items()
            ] if StatementParameterListItem is not None else []
        response = self.client.statement_execution.execute_statement(**kwargs)
        state = getattr(getattr(response, "status", None), "state", None)
        if state is not None and str(state).upper() not in ("SUCCEEDED", "SUCCESS"):
            message = getattr(getattr(response, "status", None), "error", None) or state
            raise AuthError(f"Databricks SQL failed: {message}")
        return response

    def execute(self, sql: str, params: dict[str, Any] | None = None) -> None:
        self._run(sql, params)

    def query(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        response = self._run(sql, params)
        manifest = getattr(response, "manifest", None)
        schema = getattr(manifest, "schema", None) if manifest is not None else None
        columns = [getattr(column, "name", f"col_{index}") for index, column in enumerate(getattr(schema, "columns", None) or [])]
        result = getattr(response, "result", None)
        data = getattr(result, "data_array", None) if result is not None else None
        return [dict(zip(columns, row)) for row in (data or [])]
