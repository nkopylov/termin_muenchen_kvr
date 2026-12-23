# ABOUTME: Copies every row of the bot's SQLite file into an empty Postgres database.
# ABOUTME: Run with the bot stopped: DATABASE_URL=... python -m src.copy_to_postgres bot_data.db
import os
import sys
from pathlib import Path

from sqlalchemy import func, insert, select, text
from sqlmodel import SQLModel, create_engine

import src.db_models  # noqa: F401  (registers tables on SQLModel.metadata)
from src.database import create_postgres_engine

CHUNK = 1000


def copy_database(sqlite_path: str, postgres_url: str) -> dict[str, int]:
    """Copy all tables in one transaction; returns the rows copied per table"""
    if not Path(sqlite_path).is_file():
        raise FileNotFoundError(sqlite_path)
    source = create_engine(f"sqlite:///{sqlite_path}")
    target = create_postgres_engine(postgres_url)
    counts: dict[str, int] = {}
    try:
        with source.connect() as src_conn, target.begin() as conn:
            SQLModel.metadata.create_all(conn)
            for table in SQLModel.metadata.sorted_tables:
                if conn.execute(select(table).limit(1)).first() is not None:
                    raise RuntimeError(f"{table.name} is not empty")
                rows = src_conn.execute(select(table)).mappings()
                for chunk in rows.partitions(CHUNK):
                    conn.execute(insert(table), [dict(row) for row in chunk])
                counts[table.name] = conn.execute(
                    select(func.count()).select_from(table)
                ).scalar_one()
                if "id" in table.c and counts[table.name]:
                    conn.execute(
                        text(
                            f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                            f"(SELECT max(id) FROM {table.name}))"
                        )
                    )
    finally:
        source.dispose()
        target.dispose()
    return counts


if __name__ == "__main__":
    for name, count in copy_database(sys.argv[1], os.environ["DATABASE_URL"]).items():
        print(f"{name}: {count}")
