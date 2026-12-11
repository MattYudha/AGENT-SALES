"""Tes cost-gateway (ARCHITECTURE.md 6.3): reserve → settle, prioritas, urutan kunci, adapter Claude.

Semua operasi dijalankan sebagai app_costgw (role yang sama dengan produksi).
Tes `live` memanggil Claude sungguhan (biaya < $0.001) dan hanya jalan bila ARA_LIVE=1.
"""
import os
import threading
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2 as httpx  # anthropic 2.x dibangun di atas httpx2
import pytest

from app.cost_gateway import budget
from app.cost_gateway.llm import (AgentConfig, OutputTruncated, ProviderBalanceExhausted, call_claude,
                                  estimate_input_tokens)
from app.cost_gateway.money import JAKARTA, StaleFxError, latest_fx, period_of, usd_to_idr
from app.cost_gateway.pricing import PriceNotConfigured, cost_usd, load_rates

FX = Decimal("18420")
TTL = timedelta(minutes=10)
PERIOD = period_of()
HAIKU = "claude-haiku-5-5"


@pytest.fixture()
def cfg(db):
    """Tarif, kurs, dan budget periode berjalan: total 4 jt, claude 3 jt, lead_cap 300 rb."""
    db.execute("INSERT INTO fx_rates (date, usd_idr) VALUES (%s, %s)", (datetime.now(JAKARTA).date(), FX))
    for unit, price in [("input_token", "0.10"), ("output_token", "0.50"),
                        ("cache_read", "0.01"), ("cache_write", "0.125")]:
        db.execute("INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) "
                   "VALUES ('claude', %s, %s, 'per_1m', %s, now() - interval '1 day')", (HAIKU, unit, price))
    ids = {}
    for scope, rank, limit in [("total", 1, 4_000_000), ("claude", 2, 3_000_000), ("lead_cap", 3, 300_000)]:
        ids[scope] = db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES (%s,%s,%s,%s) "
                                "RETURNING id", (scope, rank, PERIOD, limit)).fetchone()[0]
    return ids


def budgets(db):
    return {s: (sp, rs) for s, sp, rs in db.execute("SELECT scope, spent_idr, reserved_idr FROM budgets "
                                                     "WHERE period=%s", (PERIOD,)).fetchall()}


def usd_for_idr(idr: int) -> Decimal:
    """USD yang setara (sedikit di bawah) idr setelah kurs + markup 3%."""
    return (Decimal(idr) / (FX * Decimal("1.03"))).quantize(Decimal("0.000001"))


# ---------------------------------------------------------------- uang & tarif
def test_usd_to_idr_rounds_up():
    assert usd_to_idr(Decimal("0.01"), FX, Decimal("0.03")) == 190  # 189.726 → 190


def test_period_is_jakarta():
    from datetime import timezone
    # 31 Des 17:30 UTC = 1 Jan 00:30 WIB → periode Januari
    assert period_of(datetime(2026, 12, 31, 17, 30, tzinfo=timezone.utc)) == "2027-01"
    assert period_of(datetime(2026, 12, 31, 16, 59, tzinfo=timezone.utc)) == "2026-12"


def test_fx_weekend_uses_last_working_day(cfg, as_role):
    c = as_role("app_costgw")
    assert latest_fx(c, datetime.now(JAKARTA).date() + timedelta(days=2)) == FX


def test_fx_stale_fails_closed(cfg, as_role):
    with pytest.raises(StaleFxError):
        latest_fx(as_role("app_costgw"), datetime.now(JAKARTA).date() + timedelta(days=10))


def test_price_per_1m(cfg, as_role):
    rates = load_rates(as_role("app_costgw"), "claude", HAIKU)
    assert cost_usd(rates, {"input_token": 1_000_000, "output_token": 2_000_000}) == Decimal("1.10")


def test_missing_price_fails_closed(cfg, as_role):
    with pytest.raises(PriceNotConfigured):
        load_rates(as_role("app_costgw"), "claude", "claude-model-tanpa-tarif")


# ---------------------------------------------------------------- reserve / settle
def test_reserve_and_settle(cfg, as_role, db):
    c = as_role("app_costgw")
    r = budget.reserve(c, service="claude", model=HAIKU, priority="P1", est_cost_usd=Decimal("1"),
                       fx_rate=FX, expires_in=TTL)
    assert r.est_cost_idr == 18973
    assert budgets(db)["total"] == (0, 18973) and budgets(db)["claude"] == (0, 18973)
    eid = budget.settle(c, r.id, actual_cost_usd=Decimal("0.25"), usage={"output_tokens": 10})
    b = budgets(db)
    assert b["total"] == (4744, 0) and b["claude"] == (4744, 0)
    assert b["lead_cap"] == (0, 0)  # P1 tidak menyentuh lead_cap
    assert c.execute("SELECT cost_idr FROM usage_events WHERE id=%s", (eid,)).fetchone()[0] == 4744
    with pytest.raises(budget.ReservationClosed):  # tidak bisa settle dua kali
        budget.settle(c, r.id, actual_cost_usd=Decimal("0.25"))


def test_cancel_releases_without_cost(cfg, as_role, db):
    c = as_role("app_costgw")
    r = budget.reserve(c, service="claude", model=HAIKU, priority="P1", est_cost_usd=Decimal("1"),
                       fx_rate=FX, expires_in=TTL)
    budget.cancel(c, r.id)
    assert budgets(db)["total"] == (0, 0)
    assert c.execute("SELECT count(*) FROM usage_events").fetchone()[0] == 0


def test_p1_blocked_at_100(cfg, as_role):
    c = as_role("app_costgw")
    budget.reserve(c, service="claude", model=HAIKU, priority="P1", est_cost_usd=usd_for_idr(2_900_000),
                   fx_rate=FX, expires_in=TTL)
    with pytest.raises(budget.BudgetExceeded):  # claude 3 jt: 2,9 jt + 0,2 jt > 3 jt
        budget.reserve(c, service="claude", model=HAIKU, priority="P1", est_cost_usd=usd_for_idr(200_000),
                       fx_rate=FX, expires_in=TTL)


def test_p2_blocked_at_80(cfg, as_role):
    c = as_role("app_costgw")
    budget.reserve(c, service="claude", model=HAIKU, priority="P1", est_cost_usd=usd_for_idr(2_300_000),
                   fx_rate=FX, expires_in=TTL)
    # 2,3 jt + 0,2 jt = 2,5 jt > 80% × 3 jt = 2,4 jt → P2 ditolak, P1 masih boleh
    with pytest.raises(budget.BudgetExceeded):
        budget.reserve(c, service="claude", model=HAIKU, priority="P2", est_cost_usd=usd_for_idr(200_000),
                       fx_rate=FX, expires_in=TTL)
    budget.reserve(c, service="claude", model=HAIKU, priority="P1", est_cost_usd=usd_for_idr(200_000),
                   fx_rate=FX, expires_in=TTL)


def test_p0_runs_when_main_budget_full_but_capped(cfg, as_role, db):
    c = as_role("app_costgw")
    budget.reserve(c, service="claude", model=HAIKU, priority="P1", est_cost_usd=usd_for_idr(2_999_000),
                   fx_rate=FX, expires_in=TTL)
    # budget utama hampir habis, P1 ditolak…
    with pytest.raises(budget.BudgetExceeded):
        budget.reserve(c, service="claude", model=HAIKU, priority="P1", est_cost_usd=usd_for_idr(50_000),
                       fx_rate=FX, expires_in=TTL)
    # …tapi balasan lead (P0) tetap jalan, dibatasi lead_cap
    r = budget.reserve(c, service="claude", model=HAIKU, priority="P0", est_cost_usd=usd_for_idr(250_000),
                       fx_rate=FX, expires_in=TTL)
    b = budgets(db)
    assert b["lead_cap"][1] == r.est_cost_idr and b["total"][1] > 3_000_000  # tetap terhitung di total
    with pytest.raises(budget.BudgetExceeded):  # lead_cap 300 rb
        budget.reserve(c, service="claude", model=HAIKU, priority="P0", est_cost_usd=usd_for_idr(60_000),
                       fx_rate=FX, expires_in=TTL)


def test_p0_never_deepseek(cfg, as_role):
    with pytest.raises(budget.ProviderNotAllowed):
        budget.reserve(as_role("app_costgw"), service="deepseek", model="deepseek-v4-pro", priority="P0",
                       est_cost_usd=Decimal("0.01"), fx_rate=FX, expires_in=TTL)


def test_unconfigured_budget_fails_closed(cfg, as_role):
    with pytest.raises(budget.BudgetNotConfigured):  # tidak ada baris budget 'deepseek'
        budget.reserve(as_role("app_costgw"), service="deepseek", model="deepseek-v4-pro", priority="P1",
                       est_cost_usd=Decimal("0.01"), fx_rate=FX, expires_in=TTL)


def test_month_boundary_settles_to_reservation_period(cfg, as_role, db):
    """Reservasi dibuat di periode lain → settle tetap membebani periode itu, bukan periode sekarang."""
    other = "2099-01"
    for scope, rank in [("total", 1), ("claude", 2)]:
        db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES (%s,%s,%s,1000000)",
                   (scope, rank, other))
    c = as_role("app_costgw")
    r = budget.reserve(c, service="claude", model=HAIKU, priority="P1", est_cost_usd=Decimal("1"), fx_rate=FX,
                       expires_in=TTL, now=datetime(2099, 1, 31, 23, 59, tzinfo=JAKARTA))
    budget.settle(c, r.id, actual_cost_usd=Decimal("1"))
    rows = dict(db.execute("SELECT period || ':' || scope, spent_idr FROM budgets").fetchall())
    assert rows[f"{other}:total"] == 18973 and rows[f"{PERIOD}:total"] == 0


def test_concurrent_reserve_is_atomic(cfg, pg_cluster):
    """Dua reservasi paralel masing-masing 60% budget claude → tepat satu yang lolos."""
    import psycopg
    results: list[str] = []
    barrier = threading.Barrier(2)

    def worker():
        with psycopg.connect(f"host=127.0.0.1 port={pg_cluster['port']} dbname=ara_test user=app_costgw",
                             autocommit=True) as c:
            barrier.wait()
            try:
                budget.reserve(c, service="claude", model=HAIKU, priority="P1",
                               est_cost_usd=usd_for_idr(1_800_000), fx_rate=FX, expires_in=TTL)
                results.append("ok")
            except budget.BudgetExceeded:
                results.append("ditolak")

    threads = [threading.Thread(target=worker) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(results) == ["ditolak", "ok"]


# ---------------------------------------------------------------- adapter Claude (tanpa jaringan)
class FakeMessages:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.kwargs = resp, exc, None

    def create(self, **kw):
        self.kwargs = kw
        if self.exc:
            raise self.exc
        return self.resp


class FakeClient:
    def __init__(self, **kw):
        self.messages = FakeMessages(**kw)

    def with_options(self, **_):
        return self


def fake_resp(stop="end_turn", out=40):
    return SimpleNamespace(id="msg_test", stop_reason=stop,
                           content=[SimpleNamespace(type="text", text="Halo kak!")],
                           usage=SimpleNamespace(input_tokens=120, output_tokens=out,
                                                 cache_read_input_tokens=0, cache_creation_input_tokens=0))


AGENT = AgentConfig(role="lead_classifier", model=HAIKU, max_tokens=1024, priority="P0", effort="low")


def test_call_claude_settles_actual_usage(cfg, as_role, db):
    c = as_role("app_costgw")
    client = FakeClient(resp=fake_resp())
    out = call_claude(c, client, AGENT, system="Kamu asisten ARA.", messages=[{"role": "user", "content": "halo"}])
    assert out.text == "Halo kak!" and out.cost_usd == Decimal("0.000032")  # 120×0.10/1e6 + 40×0.50/1e6
    assert client.messages.kwargs["output_config"] == {"effort": "low"}
    b = budgets(db)
    assert b["lead_cap"] == (1, 0) and b["total"] == (1, 0)  # dibulatkan ke atas, reservasi lepas


def test_truncated_output_is_billed_and_raises(cfg, as_role, db):
    c = as_role("app_costgw")
    with pytest.raises(OutputTruncated):
        call_claude(c, FakeClient(resp=fake_resp(stop="max_tokens", out=1024)), AGENT,
                    system="s", messages=[{"role": "user", "content": "x"}])
    assert c.execute("SELECT stop_reason FROM usage_events").fetchone()[0] == "max_tokens"


def test_connection_error_cancels_reservation(cfg, as_role, db):
    c = as_role("app_costgw")
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    with pytest.raises(anthropic.APIConnectionError):
        call_claude(c, FakeClient(exc=err), AGENT, system="s", messages=[{"role": "user", "content": "x"}])
    assert budgets(db)["lead_cap"] == (0, 0)
    assert c.execute("SELECT status FROM budget_reservations").fetchone()[0] == "cancelled"


def test_timeout_settles_at_estimate(cfg, as_role, db):
    c = as_role("app_costgw")
    err = anthropic.APITimeoutError(request=httpx.Request("POST", "https://api.anthropic.com"))
    with pytest.raises(anthropic.APITimeoutError):
        call_claude(c, FakeClient(exc=err), AGENT, system="s", messages=[{"role": "user", "content": "x"}])
    status, est = c.execute("SELECT status, est_cost_idr FROM budget_reservations").fetchone()
    assert status == "settled" and budgets(db)["lead_cap"] == (est, 0)


def test_balance_exhausted_is_p0_incident(cfg, as_role, db):
    """Kasus nyata saat uji coba: key valid, saldo kredit 0 → 400 'credit balance is too low'."""
    c = as_role("app_costgw")
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx.Response(400, request=req, json={"type": "error", "error": {
        "type": "invalid_request_error",
        "message": "Your credit balance is too low to access the Anthropic API."}})
    err = anthropic.BadRequestError("Your credit balance is too low to access the Anthropic API.",
                                    response=resp, body=None)
    with pytest.raises(ProviderBalanceExhausted):
        call_claude(c, FakeClient(exc=err), AGENT, system="s", messages=[{"role": "user", "content": "x"}])
    assert c.execute("SELECT status FROM budget_reservations").fetchone()[0] == "cancelled"
    assert budgets(db)["lead_cap"] == (0, 0)


def test_estimate_input_tokens():
    assert estimate_input_tokens("a" * 300, [{"role": "user", "content": "b" * 300}], Decimal("3")) == 220


# ---------------------------------------------------------------- live (opsional, biaya < $0.001)
@pytest.mark.skipif(os.environ.get("ARA_LIVE") != "1", reason="set ARA_LIVE=1 untuk memanggil Claude sungguhan")
def test_live_claude_haiku(cfg, as_role, db):
    key = (Path(__file__).resolve().parents[2] / "infra/secrets/anthropic_api_key").read_text().strip()
    client = anthropic.Anthropic(api_key=key)
    c = as_role("app_costgw")
    out = call_claude(c, client, AGENT, system="Jawab satu kata saja.",
                      messages=[{"role": "user", "content": "Ibu kota Indonesia?"}])
    row = c.execute("SELECT input_tokens, output_tokens, cost_usd, cost_idr, stop_reason FROM usage_events "
                    "WHERE id=%s", (out.usage_event_id,)).fetchone()
    print(f"\nLIVE: jawaban={out.text!r} usage(in,out)={row[0]},{row[1]} biaya=${row[2]} = Rp {row[3]} stop={row[4]}")
    assert row[0] > 0 and row[1] > 0 and budgets(db)["lead_cap"][1] == 0
