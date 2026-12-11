"""Fixture PostgreSQL sementara untuk menguji migrasi, GRANT, dan trigger.

Membuat cluster baru (initdb) di folder temp, menjalankan migrasi sebagai superuser
(berperan sebagai `migrator`), lalu membuat user login per container:
    app_api ∈ api_role, app_worker ∈ worker_role, app_costgw ∈ costgw_role,
    app_iggw ∈ iggw_role, app_retention ∈ retention_role
Butuh binary PostgreSQL (initdb, pg_ctl) di PATH. Docker tidak diperlukan.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import psycopg
import pytest

from app.db.migrate import migrate

LOGIN_ROLES = {
    "app_api": "api_role",
    "app_worker": "worker_role",
    "app_costgw": "costgw_role",
    "app_iggw": "iggw_role",
    "app_retention": "retention_role",
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def pg_cluster():
    if not shutil.which("initdb"):
        pytest.skip("initdb tidak ada di PATH")
    root = Path(tempfile.mkdtemp(prefix="ara_pg_"))
    data = root / "data"
    port = _free_port()
    subprocess.run(["initdb", "-D", str(data), "-U", "postgres", "--auth=trust", "-E", "UTF8",
                    "--locale=C"], check=True, capture_output=True, timeout=120)
    log = root / "pg.log"
    # stdout/stderr ke DEVNULL: postmaster mewarisi handle pipe; kalau pakai capture_output,
    # subprocess.run akan menunggu EOF selamanya (terutama di Windows). Log server ada di pg.log.
    subprocess.run(["pg_ctl", "-D", str(data), "-l", str(log), "-w", "-t", "60", "-o",
                    f"-p {port} -c listen_addresses=127.0.0.1", "start"],
                   check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=90)
    base = f"host=127.0.0.1 port={port} user=postgres"
    try:
        with psycopg.connect(base + " dbname=postgres", autocommit=True) as c:
            c.execute("CREATE DATABASE ara_test")
        dsn = base + " dbname=ara_test"
        applied = migrate(dsn)
        assert applied, "tidak ada migrasi yang diterapkan"
        with psycopg.connect(dsn, autocommit=True) as c:
            for login, group in LOGIN_ROLES.items():
                c.execute(f"CREATE ROLE {login} LOGIN IN ROLE {group}")
        yield {"port": port, "dsn": dsn, "applied": applied}
    finally:
        subprocess.run(["pg_ctl", "-D", str(data), "-m", "fast", "-w", "stop"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture()
def db(pg_cluster):
    """Koneksi superuser untuk seed. Data dibersihkan setelah setiap tes."""
    conn = psycopg.connect(pg_cluster["dsn"], autocommit=True)
    yield conn
    # bersihkan (superuser; trigger append-only dimatikan sementara KHUSUS di tes)
    conn.execute("SET session_replication_role = replica")
    conn.execute("""TRUNCATE usage_events, audit_log, publish_jobs, template_sends, approvals,
                    reply_templates, run_steps, pipeline_runs, messages, lead_identities, leads,
                    content_items, briefs, budget_reservations, budgets, ig_tokens, ig_accounts,
                    brands, users, knowledge_versions, retention_runs, price_rates, fx_rates,
                    provider_config, credit_topups, agents RESTART IDENTITY CASCADE""")
    conn.close()


@pytest.fixture()
def as_role(pg_cluster):
    """as_role('app_worker') → koneksi autocommit sebagai user login tersebut."""
    opened: list[psycopg.Connection] = []

    def _connect(login: str) -> psycopg.Connection:
        c = psycopg.connect(f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user={login}",
                            autocommit=True)
        opened.append(c)
        return c

    yield _connect
    for c in opened:
        c.close()


@pytest.fixture()
def seed(db):
    """Data dasar: approver, viewer, brand ARA, akun IG, lead, template degrade mode, knowledge v1."""
    q = lambda sql, *a: db.execute(sql, a).fetchone()[0]  # noqa: E731
    ids = {
        "approver": q("INSERT INTO users (name,email,password_hash,role,telegram_user_id) "
                      "VALUES ('Sales Approver','approver@ara.id','x','approver',111) RETURNING id"),
        "viewer": q("INSERT INTO users (name,email,password_hash,role) "
                    "VALUES ('Viewer','viewer@ara.id','x','viewer') RETURNING id"),
        "brand": q("INSERT INTO brands (name) VALUES ('ARA Technology') RETURNING id"),
    }
    ids["ig"] = q("INSERT INTO ig_accounts (brand_id, ig_user_id, username) VALUES (%s,'17841400000000001','aratechnology') RETURNING id", ids["brand"])
    ids["lead"] = q("INSERT INTO leads (ig_account_id, username) VALUES (%s,'budi_customer') RETURNING id", ids["ig"])
    ids["template"] = q("INSERT INTO reply_templates (purpose, text, approved_by, approved_at) "
                        "VALUES ('degrade_mode','Terima kasih, tim kami segera membalas.',%s, now()) RETURNING id",
                        ids["approver"])
    db.execute("INSERT INTO knowledge_versions (version, change_class) VALUES (1,'material')")
    return ids
