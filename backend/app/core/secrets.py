"""Baca secret dari file (Docker secrets, server sendiri) ATAU env var (Railway).

Urutan: env var NAMA_BESAR → /run/secrets/<nama> → $ARA_SECRETS_DIR/<nama>.
Di Railway, variabel diset PER SERVICE, jadi isolasi tetap: hanya service pemilik yang punya nilainya.
"""
from __future__ import annotations

import os
from pathlib import Path


class MissingSecret(RuntimeError):
    pass


def get_secret(name: str, *, required: bool = True) -> str | None:
    env = os.environ.get(name.upper())
    if env:
        return env.strip()
    for base in ("/run/secrets", os.environ.get("ARA_SECRETS_DIR", "")):
        if base and (p := Path(base) / name).is_file():
            return p.read_text(encoding="utf-8").strip()
    if required:
        raise MissingSecret(f"secret '{name}' tidak ditemukan (env {name.upper()} atau file)")
    return None
