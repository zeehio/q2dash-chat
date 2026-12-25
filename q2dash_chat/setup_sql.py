"""Print workspace DDL for the configured Unity Catalog names.

Usage:
    Q2DASH_CATALOG=... Q2DASH_SCHEMA=... Q2DASH_VOLUME=... \
      python -m q2dash_chat.setup_sql > setup.sql

`Q2DASH_TABLE_PREFIX` is optional (default empty; e.g. `q2dash_`) and is
prepended to `dashboards`, `chat_messages` and `dashboard_assets` inside the
chosen schema. The app never assumes catalog, schema or volume names: all three
are required.
"""
from __future__ import annotations

import os
import sys

from .storage import render_setup_sql
from .config import _ident


def main() -> int:
    get = lambda name, default=None: (os.environ.get(name) or "").strip() or default
    missing = [name for name in ("Q2DASH_CATALOG", "Q2DASH_SCHEMA", "Q2DASH_VOLUME") if not get(name)]
    if missing:
        print("error: required environment variable(s) missing: " + ", ".join(missing), file=sys.stderr)
        return 2
    try:
        catalog = _ident("Q2DASH_CATALOG", get("Q2DASH_CATALOG", ""))
        schema = _ident("Q2DASH_SCHEMA", get("Q2DASH_SCHEMA", ""))
        volume = _ident("Q2DASH_VOLUME", get("Q2DASH_VOLUME", ""))
    except Exception as exc:
        print("error: " + str(exc), file=sys.stderr)
        return 2
    prefix = get("Q2DASH_TABLE_PREFIX", "") or ""
    try:
        if prefix:
            _ident("Q2DASH_TABLE_PREFIX", prefix)
    except Exception as exc:
        print("error: " + str(exc), file=sys.stderr)
        return 2
    sql = render_setup_sql(
        catalog,
        schema,
        volume,
        f"{prefix}dashboards",
        f"{prefix}chat_messages",
        f"{prefix}dashboard_assets",
    )
    sys.stdout.write(sql)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
