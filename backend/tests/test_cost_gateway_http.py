"""Tes HTTP cost-gateway + bootstrap DB (tanpa jaringan ke provider)."""
from datetime import datetime

import psycopg
import pytest
from fastapi.testclient import TestClient

import app.cost_gateway.main as cg
from app.cost_gateway.money import JAKARTA, period_of
from app.db.bootstrap import bootstrap

TOKEN = "svc-token-test"


@pytest.fixture()
def api(db, pg_cluster, monkeypatch):
    monkeypatch.setenv("COSTGW_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("COSTGW_DATABASE_URL",
                       f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_costgw")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy")
    db.execute("INSERT INTO agents (role, provider, model, prompt_version, max_tokens, priority) "
               "VALUES ('penulis','deepseek','deepseek-v4-1-flash','v1',800,'P1')")
    db.execute("INSERT INTO fx_rates (date, usd_idr) VALUES (%s, 18420)", (datetime.now(JAKARTA).date(),))
    for unit, price in [("input_token", "0.15"), ("output_token", "0.60")]:
        db.execute("INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) "
                   "VALUES ('deepseek','deepseek-v4-1-flash',%s,'per_1m',%s, now() - interval '1 day')", (unit, price))
    return TestClient(cg.app)


BODY = {"agent_role": "penulis", "system": "s", "messages": [{"role": "user", "content": "x"}]}


def test_requires_service_token(api):
    assert api.post("/v1/llm/complete", json=BODY).status_code == 401
    assert api.post("/v1/llm/complete", json=BODY, headers={"Authorization": "Bearer salah"}).status_code == 401


def test_unconfigured_budget_is_503_not_silent(api):
    r = api.post("/v1/llm/complete", json=BODY, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 503 and r.json()["detail"]["error"] == "COST_CONFIG"


def test_budget_exceeded_is_409(api, db):
    for scope, rank in [("total", 1), ("deepseek", 2)]:
        db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES (%s,%s,%s,1)",
                   (scope, rank, period_of()))
    r = api.post("/v1/llm/complete", json=BODY, headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 409 and r.json()["detail"]["error"] == "BUDGET_EXCEEDED"


def test_unknown_agent_404(api):
    r = api.post("/v1/llm/complete", json=dict(BODY, agent_role="tidak_ada"),
                 headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 404


def test_bootstrap_is_idempotent_and_creates_login(pg_cluster, monkeypatch):
    monkeypatch.setenv("DB_PASSWORD_APP_API", "pw-satu")
    admin = pg_cluster["dsn"]
    bootstrap(admin)          # migrasi sudah ada → tidak ada yang diterapkan ulang
    monkeypatch.setenv("DB_PASSWORD_APP_API", "pw-dua")
    bootstrap(admin)          # ALTER password, tetap anggota api_role
    with psycopg.connect(admin) as c:
        assert c.execute("SELECT pg_has_role('app_api','api_role','MEMBER')").fetchone()[0]
