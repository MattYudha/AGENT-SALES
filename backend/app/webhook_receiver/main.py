"""webhook-receiver (publik, hanya /webhooks/meta) — ARCHITECTURE.md 4.5.

Hanya tiga hal: jawab challenge verifikasi, verifikasi X-Hub-Signature-256, XADD payload mentah (JSON)
ke stream Redis `meta_events`. Tidak membuat job arq, tidak menyentuh database.
Secret: meta_app_secret, meta_verify_token, dan kredensial Redis user yang hanya boleh XADD.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time

import redis
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.core.secrets import get_secret

STREAM = "meta_events"
STREAM_MAXLEN = 50_000          # ± beberapa hari volume; dipangkas otomatis (retensi 5.2)
MAX_BODY = 1_000_000

app = FastAPI(title="ara webhook-receiver", docs_url=None, redoc_url=None, openapi_url=None)
_redis: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _redis
    if _redis is None:
        _redis = redis.Redis.from_url(os.environ["WEBHOOK_REDIS_URL"])
    return _redis


def valid_signature(body: bytes, header: str | None, secret: str) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.removeprefix("sha256="), expected)


@app.get("/webhooks/meta", response_class=PlainTextResponse)
def verify(mode: str = Query(alias="hub.mode", default=""), token: str = Query(alias="hub.verify_token", default=""),
           challenge: str = Query(alias="hub.challenge", default="")) -> str:
    if mode == "subscribe" and hmac.compare_digest(token, get_secret("meta_verify_token")):
        return challenge
    raise HTTPException(status_code=403)


@app.post("/webhooks/meta")
async def receive(request: Request) -> dict[str, str]:
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(status_code=413)
    if not valid_signature(body, request.headers.get("x-hub-signature-256"), get_secret("meta_app_secret")):
        raise HTTPException(status_code=401)
    get_redis().xadd(STREAM, {"body": body, "received_at": str(time.time())}, maxlen=STREAM_MAXLEN, approximate=True)
    return {"status": "ok"}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
