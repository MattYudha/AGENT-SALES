"""Reserve → settle dengan kunci berurutan (ARCHITECTURE.md 6.3).

Aturan yang dijaga di sini:
- Semua jalur mengunci baris budget dengan SELECT ... FOR UPDATE ORDER BY lock_rank
  (total=1 → service=2 → lead_cap=3), baik saat reserve maupun settle. Tidak pernah
  `UPDATE ... WHERE id IN (...)`, karena urutan kunci Postgres mengikuti urutan scan.
- P1: total & service ≤ limit × 100%.  P2: ≤ 80%.
- P0 (balasan lead): total & service dicatat TANPA cek limit; lead_cap dicek. P0 tidak pernah ke deepseek.
- Budget yang belum dikonfigurasi = tolak (fail closed).
- Settle memakai budget_ids yang tersimpan di reservasi (periode saat reserve), bukan dicari ulang.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

import psycopg

from .money import DEFAULT_FX_MARKUP, period_of, usd_to_idr

THRESHOLD_PCT = {"P1": 100, "P2": 80}
SERVICES = {"claude", "deepseek", "seedance"}


class BudgetError(RuntimeError):
    pass


class BudgetExceeded(BudgetError):
    """Budget tidak cukup. Pipeline masuk BLOCKED_BUDGET; untuk P0 lead dialihkan ke manusia."""


class BudgetNotConfigured(BudgetError):
    pass


class ProviderNotAllowed(BudgetError):
    """Contoh: P0 (data customer) ke deepseek."""


class ReservationClosed(BudgetError):
    pass


@dataclass(frozen=True)
class Reservation:
    id: int
    client_request_id: UUID
    est_cost_idr: int
    budget_ids: list[int]
    fx_rate: Decimal
    fx_markup: Decimal


def _lock_budgets(conn: psycopg.Connection, ids: list[int]) -> list[tuple]:
    return conn.execute(
        """SELECT id, scope, limit_idr, spent_idr, reserved_idr
           FROM budgets WHERE id = ANY(%s) ORDER BY lock_rank FOR UPDATE""",
        (ids,),
    ).fetchall()


def reserve(conn: psycopg.Connection, *, service: str, model: str, priority: str, est_cost_usd: Decimal,
            fx_rate: Decimal, fx_markup: Decimal = DEFAULT_FX_MARKUP, expires_in: timedelta,
            agent: str | None = None, run_id: int | None = None, step_id: int | None = None,
            content_id: int | None = None, lead_id: int | None = None, est_input_tokens: int | None = None,
            now: datetime | None = None) -> Reservation:
    if service not in SERVICES:
        raise ValueError(f"service tidak dikenal: {service}")
    if priority == "P0" and service == "deepseek":
        raise ProviderNotAllowed("balasan lead (P0) tidak boleh memakai deepseek")
    if priority not in ("P0", "P1", "P2"):
        raise ValueError(f"prioritas tidak dikenal: {priority}")

    period = period_of(now)
    scopes = ["total", service] + (["lead_cap"] if priority == "P0" else [])
    est_idr = usd_to_idr(est_cost_usd, fx_rate, fx_markup)

    with conn.transaction():
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM budgets WHERE period = %s AND scope = ANY(%s)", (period, scopes)).fetchall()]
        rows = _lock_budgets(conn, ids)
        found = {r[1] for r in rows}
        missing = set(scopes) - found
        if missing:
            raise BudgetNotConfigured(f"budget {period} belum dikonfigurasi untuk: {', '.join(sorted(missing))}")

        for _id, scope, limit_idr, spent, reserved in rows:
            projected = spent + reserved + est_idr
            if priority == "P0":
                if scope == "lead_cap" and projected > limit_idr:
                    raise BudgetExceeded(f"lead_cap {period} habis")
            elif projected * 100 > limit_idr * THRESHOLD_PCT[priority]:
                raise BudgetExceeded(f"budget {scope} {period} tidak cukup untuk {priority}")

        for _id, *_ in rows:  # urutan lock_rank
            conn.execute("UPDATE budgets SET reserved_idr = reserved_idr + %s WHERE id = %s", (est_idr, _id))

        rid, crid = conn.execute(
            """INSERT INTO budget_reservations
                   (budget_ids, service, model, priority, run_id, step_id, content_id, lead_id, agent,
                    est_input_tokens, est_cost_usd, fx_rate, fx_markup, est_cost_idr, expires_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now() + %s)
               RETURNING id, client_request_id""",
            ([r[0] for r in rows], service, model, priority, run_id, step_id, content_id, lead_id, agent,
             est_input_tokens, est_cost_usd, fx_rate, fx_markup, est_idr, expires_in),
        ).fetchone()
    return Reservation(rid, crid, est_idr, [r[0] for r in rows], fx_rate, fx_markup)


def _close(conn: psycopg.Connection, reservation_id: int, *, actual_cost_usd: Decimal | None,
           status: str, submit_state: str, usage: dict | None) -> int | None:
    with conn.transaction():
        res = conn.execute(
            """SELECT status, budget_ids, est_cost_idr, est_cost_usd, fx_rate, fx_markup, service, model,
                      run_id, step_id, content_id, lead_id, agent, priority
               FROM budget_reservations WHERE id = %s FOR UPDATE""",
            (reservation_id,),
        ).fetchone()
        if res is None:
            raise ReservationClosed(f"reservasi {reservation_id} tidak ada")
        (r_status, budget_ids, est_idr, est_usd, fx_rate, fx_markup, service, model,
         run_id, step_id, content_id, lead_id, agent, priority) = res
        if r_status != "active":
            raise ReservationClosed(f"reservasi {reservation_id} sudah {r_status}")

        actual_idr = usd_to_idr(actual_cost_usd, fx_rate, fx_markup) if actual_cost_usd is not None else 0
        for bid, *_ in _lock_budgets(conn, list(budget_ids)):  # urutan sama dengan reserve
            conn.execute(
                "UPDATE budgets SET reserved_idr = reserved_idr - %s, spent_idr = spent_idr + %s WHERE id = %s",
                (est_idr, actual_idr, bid),
            )

        event_id = None
        if actual_cost_usd is not None:
            u = usage or {}
            event_id = conn.execute(
                """INSERT INTO usage_events
                       (reservation_id, service, model, unit, quantity, input_tokens, output_tokens,
                        cache_read_tokens, cache_write_tokens, stop_reason, est_cost_usd, cost_usd,
                        fx_rate, fx_markup, cost_idr, run_id, step_id, content_id, lead_id, agent, priority,
                        provider_request_id, latency_ms)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   RETURNING id""",
                (reservation_id, service, model, u.get("unit"), u.get("quantity"), u.get("input_tokens"),
                 u.get("output_tokens"), u.get("cache_read_tokens"), u.get("cache_write_tokens"),
                 u.get("stop_reason"), est_usd, actual_cost_usd, fx_rate, fx_markup, actual_idr,
                 run_id, step_id, content_id, lead_id, agent, priority, u.get("provider_request_id"),
                 u.get("latency_ms")),
            ).fetchone()[0]

        conn.execute(
            "UPDATE budget_reservations SET status = %s, submit_state = %s, closed_at = now() WHERE id = %s",
            (status, submit_state, reservation_id),
        )
    return event_id


def settle(conn: psycopg.Connection, reservation_id: int, *, actual_cost_usd: Decimal,
           usage: dict | None = None) -> int:
    """Catat biaya aktual, lepas reservasi. Mengembalikan id usage_events."""
    return _close(conn, reservation_id, actual_cost_usd=actual_cost_usd, status="settled",
                  submit_state="DONE", usage=usage)


def cancel(conn: psycopg.Connection, reservation_id: int) -> None:
    """Lepas reservasi tanpa biaya (panggilan tidak pernah sampai/ditolak provider sebelum diproses)."""
    _close(conn, reservation_id, actual_cost_usd=None, status="cancelled", submit_state="FAILED", usage=None)
