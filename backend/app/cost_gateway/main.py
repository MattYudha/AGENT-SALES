"""cost-gateway HTTP (internal saja, tanpa route publik).

    uvicorn app.cost_gateway.main:app --port 8100

Endpoint:
    GET  /health
    POST /v1/llm/complete   (Authorization: Bearer <costgw_service_token>)
"""
from __future__ import annotations

import hmac
import os
from typing import Any

import anthropic
import openai
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.secrets import get_secret

from . import budget
from .llm import AgentConfig, ModelRefused, OutputTruncated, ProviderBalanceExhausted, call_claude
from .llm_openai import call_openai_compatible
from .money import StaleFxError
from .pricing import PriceNotConfigured

app = FastAPI(title="ara cost-gateway", docs_url=None, redoc_url=None, openapi_url=None)


def dsn() -> str:
    return os.environ["COSTGW_DATABASE_URL"]


def require_token(authorization: str = Header(default="")) -> None:
    expected = get_secret("costgw_service_token")
    given = authorization.removeprefix("Bearer ").strip()
    if not given or not hmac.compare_digest(given, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


class CompleteRequest(BaseModel):
    agent_role: str
    system: str
    messages: list[dict[str, Any]] = Field(min_length=1)
    run_id: int | None = None
    step_id: int | None = None
    lead_id: int | None = None
    content_id: int | None = None


def load_agent(conn: psycopg.Connection, role: str) -> AgentConfig:
    row = conn.execute(
        "SELECT role, model, max_tokens, priority, effort, timeout_s, chars_per_token, provider "
        "FROM agents WHERE role = %s AND enabled", (role,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"agent {role} tidak ada / nonaktif")
    return AgentConfig(*row)


@app.get("/health")
def health() -> dict[str, str]:
    with psycopg.connect(dsn(), connect_timeout=5) as c:
        c.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/v1/llm/complete", dependencies=[Depends(require_token)])
def complete(req: CompleteRequest) -> dict[str, Any]:
    ids = dict(run_id=req.run_id, step_id=req.step_id, lead_id=req.lead_id, content_id=req.content_id)
    with psycopg.connect(dsn(), autocommit=True) as conn:
        agent = load_agent(conn, req.agent_role)
        try:
            if agent.provider == "claude":
                client = anthropic.Anthropic(api_key=get_secret("anthropic_api_key"))
                out = call_claude(conn, client, agent, system=req.system, messages=req.messages, **ids)
            else:
                client = openai.OpenAI(api_key=get_secret("deepseek_api_key"),
                                       base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"))
                out = call_openai_compatible(conn, client, agent, system=req.system, messages=req.messages, **ids)
        except budget.ProviderNotAllowed as e:
            raise HTTPException(403, {"error": "PROVIDER_NOT_ALLOWED", "detail": str(e)})
        except budget.BudgetExceeded as e:
            raise HTTPException(409, {"error": "BUDGET_EXCEEDED", "detail": str(e)})
        except (budget.BudgetNotConfigured, PriceNotConfigured, StaleFxError) as e:
            raise HTTPException(503, {"error": "COST_CONFIG", "detail": str(e)})
        except ProviderBalanceExhausted as e:
            raise HTTPException(503, {"error": "PROVIDER_BALANCE", "detail": str(e)})
        except OutputTruncated as e:
            raise HTTPException(422, {"error": "OUTPUT_TRUNCATED", "detail": str(e)})
        except ModelRefused as e:
            raise HTTPException(422, {"error": "MODEL_REFUSED", "detail": str(e)})
    return {"text": out.text, "stop_reason": out.stop_reason, "usage": out.usage,
            "cost_usd": str(out.cost_usd), "usage_event_id": out.usage_event_id}
