"""Runner migrasi SQL berurutan.

Menerapkan file `backend/migrations/NNNN_*.sql` yang belum tercatat di `schema_migrations`,
satu transaksi per file. Dijalankan dengan role `migrator` (bukan role aplikasi).

    python -m app.db.migrate "postgresql://migrator@postgres/ara"
"""
from __future__ import annotations

import sys
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


def pending(conn: psycopg.Connection) -> list[Path]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    return [p for p in sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql")) if p.stem not in done]


def migrate(dsn: str) -> list[str]:
    applied: list[str] = []
    with psycopg.connect(dsn, autocommit=True) as conn:
        for path in pending(conn):
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.stem,))
            applied.append(path.stem)
    return applied


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python -m app.db.migrate <dsn>")
    for v in migrate(sys.argv[1]):
        print("applied", v)
