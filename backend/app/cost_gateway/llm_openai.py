"""Adapter OpenAI-compatible (DeepSeek langsung, atau lewat kenari.id untuk testing).

Pola sama dengan adapter Claude: reserve → panggil → settle (ARCHITECTURE.md 6.3).
- Dicatat sebagai service 'deepseek' (budget & tarif sendiri). P0 ke deepseek ditolak di budget.reserve.
- Retry SDK dimatikan; finish_reason 'length' → OutputTruncated; 429/4xx/koneksi → reservasi dibatalkan.
- Kuota/saldo provider habis (429 kuota paket, 402) → ProviderBalanceExhausted (insiden P0).
"""
from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

import openai
import psycopg

from . import budget
from .llm import (LLM_RESERVATION_TTL, AgentConfig, LLMResult, OutputTruncated, ProviderBalanceExhausted,
                  estimate_input_tokens)
from .money import DEFAULT_FX_MARKUP, latest_fx
from .pricing import cost_usd, load_rates

QUOTA_HINTS = ("batas paket", "kuota", "quota", "insufficient balance", "credit")


def _is_quota_error(err: openai.APIStatusError) -> bool:
    msg = str(getattr(err, "message", "") or err).lower()
    return err.status_code == 402 or (err.status_code == 429 and any(h in msg for h in QUOTA_HINTS))


def _usage(u: Any) -> dict[str, int]:
    prompt = getattr(u, "prompt_tokens", 0) or 0
    completion = getattr(u, "completion_tokens", 0) or 0
    # DeepSeek: prompt_cache_hit_tokens; OpenAI-style: prompt_tokens_details.cached_tokens
    cached = getattr(u, "prompt_cache_hit_tokens", None)
    if cached is None:
        details = getattr(u, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", 0) if details else 0
    cached = cached or 0
    return {"input_token": max(prompt - cached, 0), "cache_read": cached, "output_token": completion}


def call_openai_compatible(conn: psycopg.Connection, client: openai.OpenAI, agent: AgentConfig, *,
                           system: str, messages: list[dict], service: str = "deepseek",
                           run_id: int | None = None, step_id: int | None = None, content_id: int | None = None,
                           lead_id: int | None = None, fx_markup: Decimal = DEFAULT_FX_MARKUP) -> LLMResult:
    rates = load_rates(conn, service, agent.model)
    fx = latest_fx(conn)
    est_in = estimate_input_tokens(system, messages, agent.chars_per_token)
    est_usd = cost_usd(rates, {"input_token": est_in, "output_token": agent.max_tokens})
    res = budget.reserve(conn, service=service, model=agent.model, priority=agent.priority, est_cost_usd=est_usd,
                         fx_rate=fx, fx_markup=fx_markup, expires_in=LLM_RESERVATION_TTL, agent=agent.role,
                         run_id=run_id, step_id=step_id, content_id=content_id, lead_id=lead_id,
                         est_input_tokens=est_in)
    started = time.monotonic()
    try:
        resp = client.with_options(max_retries=0, timeout=float(agent.timeout_s)).chat.completions.create(
            model=agent.model, max_tokens=agent.max_tokens,
            messages=[{"role": "system", "content": system}, *messages])
    except openai.APITimeoutError:
        budget.settle(conn, res.id, actual_cost_usd=est_usd,
                      usage={"stop_reason": "client_timeout", "latency_ms": int((time.monotonic() - started) * 1000)})
        raise
    except openai.APIStatusError as err:
        budget.cancel(conn, res.id)
        if _is_quota_error(err):
            raise ProviderBalanceExhausted(f"kuota/saldo {service} habis: {err.status_code}") from err
        raise
    except openai.APIConnectionError:
        budget.cancel(conn, res.id)
        raise

    q = _usage(resp.usage)
    actual = cost_usd(rates, q)
    choice = resp.choices[0]
    usage = {"input_tokens": q["input_token"] + q["cache_read"], "output_tokens": q["output_token"],
             "cache_read_tokens": q["cache_read"], "cache_write_tokens": 0, "stop_reason": choice.finish_reason,
             "provider_request_id": resp.id, "latency_ms": int((time.monotonic() - started) * 1000)}
    event_id = budget.settle(conn, res.id, actual_cost_usd=actual, usage=usage)
    if choice.finish_reason == "length":
        raise OutputTruncated(f"{agent.role}: output terpotong di max_tokens={agent.max_tokens}")
    return LLMResult(text=choice.message.content or "", stop_reason=choice.finish_reason, usage=usage,
                     reservation_id=res.id, usage_event_id=event_id, cost_usd=actual, raw=resp)
