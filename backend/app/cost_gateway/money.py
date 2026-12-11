"""Uang, kurs, dan periode budget (ARCHITECTURE.md 6.3, 6.7, 6.8).

Semua nilai uang memakai Decimal (USD) atau int (IDR). Tidak ada float.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from zoneinfo import ZoneInfo

import psycopg

JAKARTA = ZoneInfo("Asia/Jakarta")
DEFAULT_FX_MARKUP = Decimal("0.03")
FX_MAX_AGE_DAYS = 5  # JISDOR hanya hari kerja; libur panjang + akhir pekan masih tertutup


class StaleFxError(RuntimeError):
    """Kurs terakhir terlalu lama atau tidak ada. Gateway menolak (fail closed) dan mengirim alert."""


def period_of(now: datetime | None = None) -> str:
    """Periode budget = bulan kalender di Asia/Jakarta, format 'YYYY-MM'."""
    now = now or datetime.now(tz=JAKARTA)
    if now.tzinfo is None:
        raise ValueError("datetime harus timezone-aware")
    return now.astimezone(JAKARTA).strftime("%Y-%m")


def usd_to_idr(cost_usd: Decimal, fx_rate: Decimal, fx_markup: Decimal = DEFAULT_FX_MARKUP) -> int:
    """cost_idr = ceil(cost_usd × fx_rate × (1 + fx_markup)). Selalu dibulatkan ke atas (konservatif)."""
    if cost_usd < 0:
        raise ValueError("biaya negatif hanya boleh lewat adjustment")
    value = (cost_usd * fx_rate * (Decimal(1) + fx_markup)).to_integral_value(rounding=ROUND_CEILING)
    return int(value)


def latest_fx(conn: psycopg.Connection, on: date | None = None) -> Decimal:
    """Kurs terakhir dengan date <= hari ini (WIB). Akhir pekan/libur memakai hari kerja terakhir."""
    on = on or datetime.now(tz=JAKARTA).date()
    row = conn.execute(
        "SELECT date, usd_idr FROM fx_rates WHERE date <= %s ORDER BY date DESC LIMIT 1", (on,)
    ).fetchone()
    if row is None:
        raise StaleFxError("belum ada kurs di fx_rates")
    fx_date, rate = row
    if (on - fx_date) > timedelta(days=FX_MAX_AGE_DAYS):
        raise StaleFxError(f"kurs terakhir {fx_date} lebih dari {FX_MAX_AGE_DAYS} hari")
    return Decimal(rate)


def ceil_div(a: int, b: Decimal) -> int:
    return math.ceil(Decimal(a) / b)
