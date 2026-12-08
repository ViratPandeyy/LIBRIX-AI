#!/usr/bin/env python3
"""One-time, non-destructive migration from the local LIBRIX SQLite DB.

Run locally after setting LIBRIX_DATABASE_URL to the empty Neon database URL:
  python scripts/migrate_sqlite_to_postgres.py --source ./librix.db

The script refuses to copy into a target database that already contains rows.
It preserves primary keys so book, user, loan and reservation relationships stay
intact. It never prints credentials or record contents.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import MetaData, Table, create_engine, select, text, func

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from app.database import DATABASE_URL, Base  # noqa: E402
from app import models  # noqa: F401,E402 - register model metadata

TABLE_ORDER = ["shelves", "books", "users", "book_copies", "loans", "reservations"]


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely copy LIBRIX SQLite records to PostgreSQL.")
    parser.add_argument("--source", default=str(ROOT / "librix.db"), help="Path to the source librix.db")
    args = parser.parse_args()
    source_path = Path(args.source).expanduser().resolve()

    if not source_path.is_file():
        parser.error(f"Source database not found: {source_path}")
    if DATABASE_URL.startswith("sqlite"):
        parser.error("LIBRIX_DATABASE_URL must point to your Neon PostgreSQL database, not SQLite.")

    # Check the SQLite source before connecting to or modifying the destination.
    with sqlite3.connect(source_path) as raw:
        integrity = raw.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Source SQLite database failed integrity_check: {integrity}")
        source_tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = set(TABLE_ORDER) - source_tables
        if missing:
            raise RuntimeError(f"Source database is missing expected tables: {', '.join(sorted(missing))}")
        source_counts = {name: raw.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                         for name in TABLE_ORDER}

    source_engine = create_engine(f"sqlite:///{source_path}", future=True)
    target_engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)
    try:
        Base.metadata.create_all(bind=target_engine)
        source_meta = MetaData()
        source_meta.reflect(bind=source_engine, only=TABLE_ORDER)

        with target_engine.begin() as target:
            existing_counts = {
                name: target.execute(select(func.count()).select_from(Base.metadata.tables[name])).scalar_one()
                for name in TABLE_ORDER
            }
            populated = {name: count for name, count in existing_counts.items() if count}
            if populated:
                raise RuntimeError(
                    "Target database is not empty; migration stopped without changing it. "
                    "Existing row counts: " + ", ".join(f"{k}={v}" for k, v in populated.items())
                )

            for name in TABLE_ORDER:
                src_table = Table(name, source_meta, autoload_with=source_engine)
                dst_table = Base.metadata.tables[name]
                with source_engine.connect() as source:
                    rows = [dict(row) for row in source.execute(select(src_table)).mappings().all()]
                if rows:
                    target.execute(dst_table.insert(), rows)
                print(f"Copied {name}: {len(rows)} rows")

            # Explicit IDs are retained during migration; advance PostgreSQL's
            # SERIAL sequences so newly-created rows do not collide with them.
            if target_engine.dialect.name == "postgresql":
                for name in TABLE_ORDER:
                    target.execute(text(
                        f"SELECT setval(pg_get_serial_sequence('{name}', 'id'), "
                        f"COALESCE((SELECT MAX(id) FROM {name}), 1), "
                        f"(SELECT MAX(id) IS NOT NULL FROM {name}))"
                    ))

        # Verify every migrated table after the committed transaction.
        with target_engine.connect() as target:
            target_counts = {
                name: target.execute(select(func.count()).select_from(Base.metadata.tables[name])).scalar_one()
                for name in TABLE_ORDER
            }
        if target_counts != source_counts:
            raise RuntimeError(f"Post-migration counts differ. Source={source_counts}; target={target_counts}")

        print("\nMigration completed and row counts match.")
        print("Source integrity: ok")
        print("Target database: connected")
        return 0
    finally:
        source_engine.dispose()
        target_engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
