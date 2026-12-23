"""Print workspace DDL for the configured Unity Catalog names.

Usage:
    Q2DASH_CATALOG=... Q2DASH_SCHEMA=... Q2DASH_VOLUME=... \
      python -m q2dash_chat.setup_sql > setup.sql

`Q2DASH_DASHBOARDS_TABLE` and `Q2DASH_CHAT_TABLE` are optional and default to
`dashboards` and `chat_messages` inside the chosen schema. The app never
assumes catalog, schema or volume names: all three are required.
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
    sql = render_setup_sql(
        catalog,
        schema,
        volume,
        get("Q2DASH_DASHBOARDS_TABLE", "dashboards"),
        get("Q2DASH_CHAT_TABLE", "chat_messages"),
    )
    sys.stdout.write(sql)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
