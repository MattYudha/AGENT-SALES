"""Kanonikalisasi payload approval dan HMAC (ARCHITECTURE.md 5.1).

Dipakai oleh api, worker, dan ig-gateway. Ketiganya WAJIB menghasilkan byte yang identik
untuk payload yang sama, jadi jangan menyalin logika ini ke tempat lain.

Aturan:
1. Semua string (termasuk key dict) dinormalisasi Unicode NFC.
2. Float dilarang (ID dan angka disimpan sebagai str atau int).
3. json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False) → UTF-8.
4. payload_hash = HMAC-SHA256(key, bytes_kanonik) dalam hex.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import unicodedata
from typing import Any

ANONYMIZED_FIELDS = ("text", "target")


class CanonicalizationError(ValueError):
    """Payload mengandung tipe yang tidak boleh ada di payload approval."""


def _normalize(value: Any, path: str = "$") -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        raise CanonicalizationError(f"float tidak diizinkan di payload ({path}); pakai str atau int")
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise CanonicalizationError(f"key dict harus str ({path})")
            nk = unicodedata.normalize("NFC", k)
            if nk in out:
                raise CanonicalizationError(f"key duplikat setelah normalisasi NFC: {nk!r} ({path})")
            out[nk] = _normalize(v, f"{path}.{nk}")
        return out
    if isinstance(value, (list, tuple)):
        return [_normalize(v, f"{path}[{i}]") for i, v in enumerate(value)]
    raise CanonicalizationError(f"tipe {type(value).__name__} tidak diizinkan ({path})")


def canonical_bytes(payload: dict[str, Any]) -> bytes:
    """Bentuk kanonik payload sebagai bytes UTF-8."""
    if not isinstance(payload, dict):
        raise CanonicalizationError("payload harus dict")
    normalized = _normalize(payload)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def payload_hash(payload: dict[str, Any], key: bytes) -> str:
    """HMAC-SHA256 hex dari bentuk kanonik payload."""
    if not key:
        raise ValueError("kunci HMAC kosong")
    return hmac.new(key, canonical_bytes(payload), hashlib.sha256).hexdigest()


def verify_payload_hash(payload: dict[str, Any], expected_hex: str, key: bytes) -> bool:
    """Bandingkan hash dengan waktu konstan."""
    return hmac.compare_digest(payload_hash(payload, key), expected_hex)


def anonymized(payload: dict[str, Any]) -> dict[str, Any]:
    """Bentuk payload setelah anonimisasi retensi (5.2): text dan target menjadi None.

    Harus sama dengan aturan trigger DB:  NEW.payload_json = OLD.payload_json || '{"text":null,"target":null}'
    """
    out = dict(payload)
    for f in ANONYMIZED_FIELDS:
        out[f] = None
    return out
