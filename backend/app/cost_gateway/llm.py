"""LLM adapter Claude: reserve → panggil → settle (ARCHITECTURE.md 6.2, 6.3).

- Retry bawaan SDK dimatikan (max_retries=0). Retry dikelola pipeline, tiap percobaan reservasi sendiri.
- Timeout per agent (default 120 dtk), jauh di bawah expires_at reservasi.
- stop_reason 'max_tokens' → OutputTruncated (biaya tetap dicatat; output tidak boleh dipakai).
- Timeout → settle sebesar estimasi (konservatif); dikoreksi rekonsiliasi mingguan.
- Error sebelum diproses provider (koneksi, 4xx, 429) → reservasi dibatalkan.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

import anthropic
import psycopg

from . import budget
from .money import DEFAULT_FX_MARKUP, latest_fx
from .pricing import cost_usd, load_rates

LLM_RESERVATION_TTL = timedelta(minutes=10)
INPUT_MARGIN = Decimal("1.10")


class OutputTruncated(RuntimeError):
    """Model berhenti karena max_tokens. Ulangi sekali dengan max_tokens ×2, lalu anggap gagal."""


class ModelRefused(RuntimeError):
    pass


class ProviderBalanceExhausted(RuntimeError):
    """Saldo kredit provider habis (akun prepaid). Insiden P0: notifikasi + degrade mode lead (4.2, 6.8)."""


def _is_balance_error(err: anthropic.APIStatusError) -> bool:
    msg = str(getattr(err, "message", "") or err).lower()
    return err.status_code in (400, 402, 403) and ("credit balance" in msg or "billing" in msg)


@dataclass(frozen=True)
class AgentConfig:
    role: str
    model: str
    max_tokens: int
    priority: str
    effort: str | None = None
    timeout_s: int = 120
    chars_per_token: Decimal = Decimal("3.0")
    provider: str = "claude"


@dataclass
class LLMResult:
    text: str
    stop_reason: str
    usage: dict[str, Any]
    reservation_id: int
    usage_event_id: int
    cost_usd: Decimal
    raw: Any = field(repr=False, default=None)


def _chars(system: str | list, messages: list[dict]) -> int:
    def flat(x: Any) -> int:
        if isinstance(x, str):
            return len(x)
        if isinstance(x, list):
            return sum(flat(i) for i in x)
        if isinstance(x, dict):
            return sum(flat(v) for k, v in x.items() if k in ("text", "content"))
        return 0
    return flat(system) + flat(messages)


def estimate_input_tokens(system: str | list, messages: list[dict], chars_per_token: Decimal) -> int:
    """Estimasi lokal (tanpa panggilan API): karakter ÷ chars_per_token × margin 10%. Gambar belum didukung."""
    return math.ceil(Decimal(_chars(system, messages)) / chars_per_token * INPUT_MARGIN)


def _usage_quantities(u: Any) -> dict[str, int]:
    return {
        "input_token": getattr(u, "input_tokens", 0) or 0,
        "output_token": getattr(u, "output_tokens", 0) or 0,
        "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
        "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
    }


def call_claude(conn: psycopg.Connection, client: anthropic.Anthropic, agent: AgentConfig, *,
                system: str | list, messages: list[dict], run_id: int | None = None,
                step_id: int | None = None, lead_id: int | None = None, content_id: int | None = None,
                fx_markup: Decimal = DEFAULT_FX_MARKUP) -> LLMResult:
    if agent.provider != "claude":
        raise ValueError("call_claude hanya untuk provider claude")
    rates = load_rates(conn, "claude", agent.model)
    fx = latest_fx(conn)
    est_in = estimate_input_tokens(system, messages, agent.chars_per_token)
    est_usd = cost_usd(rates, {"input_token": est_in, "output_token": agent.max_tokens})

    res = budget.reserve(conn, service="claude", model=agent.model, priority=agent.priority,
                         est_cost_usd=est_usd, fx_rate=fx, fx_markup=fx_markup,
                         expires_in=LLM_RESERVATION_TTL, agent=agent.role, run_id=run_id,
                         step_id=step_id, lead_id=lead_id, content_id=content_id, est_input_tokens=est_in)

    kwargs: dict[str, Any] = dict(model=agent.model, max_tokens=agent.max_tokens, system=system, messages=messages)
    if agent.effort:
        kwargs["output_config"] = {"effort": agent.effort}
    started = time.monotonic()
    try:
        resp = client.with_options(max_retries=0, timeout=float(agent.timeout_s)).messages.create(**kwargs)
    except anthropic.APITimeoutError:
        # mungkin tetap diproses & ditagih: catat sebesar estimasi
        budget.settle(conn, res.id, actual_cost_usd=est_usd,
                      usage={"stop_reason": "client_timeout", "latency_ms": int((time.monotonic() - started) * 1000)})
        raise
    except anthropic.APIStatusError as err:
        budget.cancel(conn, res.id)
        if _is_balance_error(err):
            raise ProviderBalanceExhausted(f"saldo kredit Anthropic habis (request_id={err.request_id})") from err
        raise
    except anthropic.APIConnectionError:
        budget.cancel(conn, res.id)
        raise

    q = _usage_quantities(resp.usage)
    actual = cost_usd(rates, q)
    usage = {
        "input_tokens": q["input_token"], "output_tokens": q["output_token"],
        "cache_read_tokens": q["cache_read"], "cache_write_tokens": q["cache_write"],
        "stop_reason": resp.stop_reason, "provider_request_id": getattr(resp, "_request_id", None) or resp.id,
        "latency_ms": int((time.monotonic() - started) * 1000),
    }
    event_id = budget.settle(conn, res.id, actual_cost_usd=actual, usage=usage)

    if resp.stop_reason == "max_tokens":
        raise OutputTruncated(f"{agent.role}: output terpotong di max_tokens={agent.max_tokens}")
    if resp.stop_reason == "refusal":
        raise ModelRefused(f"{agent.role}: model menolak")
    text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
    return LLMResult(text=text, stop_reason=resp.stop_reason, usage=usage, reservation_id=res.id,
                     usage_event_id=event_id, cost_usd=actual, raw=resp)
