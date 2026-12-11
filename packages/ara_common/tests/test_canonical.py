"""Test vector kanonikalisasi (ARCHITECTURE.md 5.1).

Nilai EXPECTED_* dibekukan. Kalau tes ini gagal setelah perubahan kode, berarti hash
approval lama tidak lagi bisa diverifikasi — JANGAN ubah nilai expected tanpa migrasi.
Tes yang sama harus lolos di api, worker, dan ig-gateway (semuanya memakai paket ini).
"""
import unicodedata

import pytest

from ara_common import (
    CanonicalizationError,
    anonymized,
    canonical_bytes,
    payload_hash,
    verify_payload_hash,
)

KEY = b"test-key-ara-common-v1"

VECTOR_DM = {
    "action": "send_dm",
    "ig_account_id": "17841400000000001",
    "target": {"recipient_id": "1234567890"},
    "text": "Halo kak, harga paket Starter Rp 1.500.000/bulan ya ✨",
    "asset_keys": [],
}
EXPECTED_DM_BYTES = (
    '{"action":"send_dm","asset_keys":[],"ig_account_id":"17841400000000001",'
    '"target":{"recipient_id":"1234567890"},'
    '"text":"Halo kak, harga paket Starter Rp 1.500.000/bulan ya ✨"}'
).encode("utf-8")
EXPECTED_DM_HASH = "ac69fccae75ef9aca0d7e0d58d1db465ecc7ec161d083f5cd0cebfe867577010"

VECTOR_POST = {
    "action": "publish_post",
    "ig_account_id": "17841400000000001",
    "text": "Café ARA",  # é sebagai satu code point (NFC)
    "asset_keys": [{"key": "sha256/ab12", "sha256": "ab12"}],
}
EXPECTED_POST_HASH = "1bfdef09fbfbf0bc2127b6cbe263009040121fb0daf0cb2c7e784a544af652ac"


def test_dm_vector_bytes_and_hash():
    assert canonical_bytes(VECTOR_DM) == EXPECTED_DM_BYTES
    assert payload_hash(VECTOR_DM, KEY) == EXPECTED_DM_HASH


def test_post_vector_hash():
    assert payload_hash(VECTOR_POST, KEY) == EXPECTED_POST_HASH


def test_key_order_does_not_matter():
    reordered = dict(reversed(list(VECTOR_DM.items())))
    assert payload_hash(reordered, KEY) == EXPECTED_DM_HASH


def test_nfd_text_from_telegram_hashes_same_as_nfc():
    nfd = dict(VECTOR_POST, text=unicodedata.normalize("NFD", VECTOR_POST["text"]))
    assert nfd["text"] != VECTOR_POST["text"]  # memang beda secara byte
    assert payload_hash(nfd, KEY) == EXPECTED_POST_HASH


def test_float_rejected():
    with pytest.raises(CanonicalizationError):
        canonical_bytes({"price": 1500000.0})


def test_target_is_part_of_hash():
    other_target = dict(VECTOR_DM, target={"recipient_id": "9999999999"})
    assert payload_hash(other_target, KEY) != EXPECTED_DM_HASH


def test_different_key_gives_different_hash():
    assert payload_hash(VECTOR_DM, b"other-key") != EXPECTED_DM_HASH


def test_verify_constant_time():
    assert verify_payload_hash(VECTOR_DM, EXPECTED_DM_HASH, KEY)
    assert not verify_payload_hash(VECTOR_DM, "0" * 64, KEY)


def test_anonymized_shape_matches_db_rule():
    a = anonymized(VECTOR_DM)
    assert a["text"] is None and a["target"] is None
    assert a["action"] == "send_dm"
    assert payload_hash(a, KEY) != EXPECTED_DM_HASH  # hash lama tidak cocok lagi (disengaja)


def test_empty_key_rejected():
    with pytest.raises(ValueError):
        payload_hash(VECTOR_DM, b"")
