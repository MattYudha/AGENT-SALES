"""Tes adapter OpenAI-compatible (DeepSeek / kenari). Live hanya bila ARA_LIVE_KENARI=1."""
import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx2 as httpx
import openai
import pytest

from app.cost_gateway import budget
from app.cost_gateway.llm import AgentConfig, OutputTruncated, ProviderBalanceExhausted
from app.cost_gateway.llm_openai import call_openai_compatible
from app.cost_gateway.money import JAKARTA, period_of

MODEL = "deepseek-v4-1-flash"
WRITER = AgentConfig(role="penulis", model=MODEL, max_tokens=800, priority="P1", provider="deepseek")


@pytest.fixture()
def ds(db):
    db.execute("INSERT INTO fx_rates (date, usd_idr) VALUES (%s, 18420)", (datetime.now(JAKARTA).date(),))
    # tarif SEMENTARA (perkiraan DeepSeek V4.1 Flash, per 1 juta token) — ganti dengan tarif kenari yang sebenarnya
    for unit, price in [("input_token", "0.15"), ("cache_read", "0.003"), ("output_token", "0.60")]:
        db.execute("INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) "
                   "VALUES ('deepseek', %s, %s, 'per_1m', %s, now() - interval '1 day')", (MODEL, unit, price))
    for scope, rank, limit in [("total", 1, 4_000_000), ("deepseek", 2, 500_000)]:
        db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES (%s,%s,%s,%s)",
                   (scope, rank, period_of(), limit))


class Fake:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc = resp, exc
        self.chat = SimpleNamespace(completions=self)

    def with_options(self, **_):
        return self

    def create(self, **kw):
        if self.exc:
            raise self.exc
        return self.resp


def resp(finish="stop", prompt=200, cached=50, completion=100):
    return SimpleNamespace(id="chatcmpl-test", choices=[SimpleNamespace(
        finish_reason=finish, message=SimpleNamespace(content="Caption ARA"))],
        usage=SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, prompt_cache_hit_tokens=cached))


def test_settles_with_cache_split(ds, as_role):
    c = as_role("app_costgw")
    out = call_openai_compatible(c, Fake(resp()), WRITER, system="s", messages=[{"role": "user", "content": "x"}])
    # 150×0.15 + 50×0.003 + 100×0.60 per 1e6
    assert out.text == "Caption ARA" and out.cost_usd == Decimal("0.00008265")


def test_length_is_truncated(ds, as_role):
    with pytest.raises(OutputTruncated):
        call_openai_compatible(as_role("app_costgw"), Fake(resp(finish="length")), WRITER, system="s",
                               messages=[{"role": "user", "content": "x"}])


def test_quota_429_is_balance_incident(ds, as_role):
    """Kasus nyata saat uji coba kenari: 429 'Batas paket untuk model ini sudah terpakai'."""
    c = as_role("app_costgw")
    r = httpx.Response(429, request=httpx.Request("POST", "https://kenari.id/v1/chat/completions"))
    err = openai.RateLimitError("Batas paket untuk model ini sudah terpakai untuk jendela ini.", response=r, body=None)
    with pytest.raises(ProviderBalanceExhausted):
        call_openai_compatible(c, Fake(exc=err), WRITER, system="s", messages=[{"role": "user", "content": "x"}])
    assert c.execute("SELECT status FROM budget_reservations").fetchone()[0] == "cancelled"


def test_lead_reply_cannot_use_deepseek(ds, as_role):
    lead_agent = AgentConfig(role="lead_responder", model=MODEL, max_tokens=800, priority="P0", provider="deepseek")
    with pytest.raises(budget.ProviderNotAllowed):
        call_openai_compatible(as_role("app_costgw"), Fake(resp()), lead_agent, system="s",
                               messages=[{"role": "user", "content": "x"}])


@pytest.mark.skipif(os.environ.get("ARA_LIVE_KENARI") != "1", reason="set ARA_LIVE_KENARI=1")
def test_live_kenari(ds, as_role, db):
    """Model diatur lewat ARA_KENARI_MODEL (default deepseek-v4-1-flash). Hanya data dummy."""
    model = os.environ.get("ARA_KENARI_MODEL", MODEL)
    if model != MODEL:  # tarif sementara yang sama untuk model uji lain
        for unit, price in [("input_token", "0.15"), ("cache_read", "0.003"), ("output_token", "0.60")]:
            db.execute("INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) "
                       "VALUES ('deepseek', %s, %s, 'per_1m', %s, now() - interval '1 day')", (model, unit, price))
    key = (Path(__file__).resolve().parents[2] / "infra/secrets/kenari_api_key").read_text().strip()
    client = openai.OpenAI(api_key=key, base_url="https://kenari.id/v1")
    agent = AgentConfig(role="penulis", model=model, max_tokens=1500, priority="P1", provider="deepseek")
    c = as_role("app_costgw")
    out = call_openai_compatible(c, client, agent, system="Kamu copywriter. Jawab singkat.",
                                 messages=[{"role": "user", "content": "Tulis 1 kalimat caption Instagram untuk "
                                            "jasa pembuatan website ARA Technology."}])
    row = c.execute("SELECT input_tokens, output_tokens, cost_usd, cost_idr FROM usage_events WHERE id=%s",
                    (out.usage_event_id,)).fetchone()
    print(f"\nLIVE kenari [{model}]: {out.text!r}\n  usage in/out={row[0]}/{row[1]} biaya=${row[2]} = Rp {row[3]}")
    assert out.text.strip()
