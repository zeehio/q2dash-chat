"""Recreate source.sqlite with small deterministic sample sales data."""
from __future__ import annotations

import sqlite3
from pathlib import Path

ROWS = [
    ("North", "Books", 120.0, "2026-01-05"),
    ("North", "Books", 80.0, "2026-01-12"),
    ("North", "Games", 210.0, "2026-01-19"),
    ("North", "Games", 140.0, "2026-02-02"),
    ("South", "Books", 95.0, "2026-01-05"),
    ("South", "Books", 65.0, "2026-01-26"),
    ("South", "Games", 180.0, "2026-02-02"),
    ("South", "Games", 160.0, "2026-02-09"),
    ("East", "Books", 110.0, "2026-01-12"),
    ("East", "Games", 230.0, "2026-02-09"),
    ("West", "Books", 70.0, "2026-01-19"),
    ("West", "Games", 150.0, "2026-02-16"),
]


def main() -> None:
    target = Path(__file__).with_name("source.sqlite")
    if target.exists():
        target.unlink()
    con = sqlite3.connect(target)
    con.execute(
        "CREATE TABLE sales (region TEXT NOT NULL, category TEXT NOT NULL, revenue REAL NOT NULL, sale_date TEXT NOT NULL)"
    )
    con.executemany("INSERT INTO sales VALUES (?, ?, ?, ?)", ROWS)
    con.commit()
    con.close()
    print(f"wrote {target} ({len(ROWS)} rows)")


if __name__ == "__main__":
    main()
