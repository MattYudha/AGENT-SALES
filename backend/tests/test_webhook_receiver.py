"""Tes webhook-receiver: challenge, signature, XADD (Redis palsu, tanpa jaringan)."""
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

import app.webhook_receiver.main as wr

SECRET, VERIFY = "test-app-secret", "test-verify-token"


class FakeRedis:
    def __init__(self):
        self.added = []

    def xadd(self, stream, fields, **kw):
        self.added.append((stream, fields, kw))


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("META_APP_SECRET", SECRET)
    monkeypatch.setenv("META_VERIFY_TOKEN", VERIFY)
    fake = FakeRedis()
    monkeypatch.setattr(wr, "_redis", fake)
    return TestClient(wr.app), fake


def sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def test_challenge_ok(client):
    c, _ = client
    r = c.get("/webhooks/meta", params={"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "123"})
    assert r.status_code == 200 and r.text == "123"


def test_challenge_wrong_token(client):
    c, _ = client
    r = c.get("/webhooks/meta", params={"hub.mode": "subscribe", "hub.verify_token": "salah", "hub.challenge": "1"})
    assert r.status_code == 403


def test_valid_signature_goes_to_stream(client):
    c, fake = client
    body = json.dumps({"object": "instagram", "entry": []}).encode()
    r = c.post("/webhooks/meta", content=body, headers={"X-Hub-Signature-256": sign(body)})
    assert r.status_code == 200
    stream, fields, kw = fake.added[0]
    assert stream == "meta_events" and fields["body"] == body and kw["maxlen"] == wr.STREAM_MAXLEN


@pytest.mark.parametrize("sig", [None, "sha256=deadbeef", "sha1=abc"])
def test_bad_signature_rejected_and_not_queued(client, sig):
    c, fake = client
    body = b'{"object":"instagram"}'
    headers = {"X-Hub-Signature-256": sig} if sig else {}
    assert c.post("/webhooks/meta", content=body, headers=headers).status_code == 401
    assert fake.added == []
