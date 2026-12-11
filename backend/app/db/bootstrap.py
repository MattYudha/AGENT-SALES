"""Migrasi + user login per container, idempotent. Dipakai sebagai pre-deploy di Railway.

    DATABASE_URL=<dsn admin> DB_PASSWORD_APP_API=... python -m app.db.bootstrap

User login (app_api, app_worker, app_costgw, app_iggw, app_retention) dibuat/di-update passwordnya
hanya bila env DB_PASSWORD_<USER> tersedia. Setiap service lalu terhubung dengan user miliknya sendiri.
"""
from __future__ import annotations

import os
import sys

import psycopg
from psycopg import sql

from .migrate import migrate

LOGIN_ROLES = {
    "app_api": "api_role",
    "app_worker": "worker_role",
    "app_costgw": "costgw_role",
    "app_iggw": "iggw_role",
    "app_retention": "retention_role",
}


def bootstrap(admin_dsn: str) -> None:
    for v in migrate(admin_dsn):
        print("migrasi diterapkan:", v)
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        for login, group in LOGIN_ROLES.items():
            pw = os.environ.get(f"DB_PASSWORD_{login.upper()}")
            if not pw:
                print(f"lewati {login}: DB_PASSWORD_{login.upper()} tidak diset")
                continue
            exists = c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (login,)).fetchone()
            verb = "ALTER" if exists else "CREATE"
            c.execute(sql.SQL("{} ROLE {} LOGIN PASSWORD {}").format(
                sql.SQL(verb), sql.Identifier(login), sql.Literal(pw)))
            c.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(group), sql.Identifier(login)))
            print(f"{verb.lower()} {login} ∈ {group}")


if __name__ == "__main__":
    dsn = os.environ.get("DATABASE_URL") or (sys.argv[1] if len(sys.argv) > 1 else None)
    if not dsn:
        sys.exit("set DATABASE_URL (dsn admin)")
    bootstrap(dsn)
