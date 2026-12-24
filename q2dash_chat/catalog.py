"""On-demand catalog/schema/table metadata tools."""
from __future__ import annotations

import re
from typing import Any

from .databricks import CatalogClient

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$-]*$")


class CatalogError(RuntimeError):
    pass


def _validate_part(part: str, label: str) -> str:
    part = part.strip()
    if not _IDENT.match(part):
        raise CatalogError(f"invalid {label} identifier {part!r}")
    return part


def validate_full_name(full_name: str) -> str:
    parts = [p for p in full_name.strip().split(".")]
    if len(parts) not in (2, 3):
        raise CatalogError("table names must be qualified as catalog.schema.table (or schema.table where supported)")
    return ".".join(_validate_part(part, "table") for part in parts)


class CatalogService:
    def __init__(self, client: CatalogClient) -> None:
        self.client = client
        self._catalogs: list[str] | None = None
        self._schemas: dict[str, list[str]] = {}

    def catalogs(self, refresh: bool = False) -> list[str]:
        if self._catalogs is None or refresh:
            self._catalogs = sorted(self.client.list_catalogs())
        return list(self._catalogs)

    def schemas(self, catalog: str, refresh: bool = False) -> list[str]:
        catalog = _validate_part(catalog, "catalog")
        if refresh or catalog not in self._schemas:
            self._schemas[catalog] = sorted(self.client.list_schemas(catalog))
        return list(self._schemas[catalog])

    def tables(self, catalog: str, schema: str) -> list[str]:
        catalog = _validate_part(catalog, "catalog")
        schema = _validate_part(schema, "schema")
        return sorted(self.client.list_tables(catalog, schema))

    def describe(self, full_name: str, detailed: bool = False) -> dict[str, Any]:
        return self.client.describe_table(validate_full_name(full_name), detailed=detailed)

    def profile_table(
        self,
        full_name: str,
        columns: list[str] | None = None,
        top_n: int = 20,
    ) -> dict[str, Any]:
        profiler = getattr(self.client, "profile_table", None)
        if profiler is None:
            raise CatalogError("this catalog adapter does not support column profiling")
        return profiler(validate_full_name(full_name), columns=columns, top_n=top_n)

    def compact(self, full_name: str) -> dict[str, Any]:
        return self.describe(full_name, detailed=False)

    def directory_summary(self, max_schemas_per_catalog: int = 50) -> list[dict[str, Any]]:
        result = []
        for catalog in self.catalogs()[:50]:
            try:
                schemas = self.schemas(catalog)[:max_schemas_per_catalog]
            except Exception:
                schemas = []
            result.append({"catalog": catalog, "schemas": schemas})
        return result
