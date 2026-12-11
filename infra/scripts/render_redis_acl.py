"""Render infra/redis/users.acl dari template + password di infra/secrets.

    python infra/scripts/render_redis_acl.py

Password diambil dari file secrets/redis_password_<user>. Hasil render tidak di-commit.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
TEMPLATE = INFRA / "redis" / "users.acl.template"
OUTPUT = INFRA / "redis" / "users.acl"
SECRETS = INFRA / "secrets"


def main() -> int:
    text = TEMPLATE.read_text(encoding="utf-8")
    missing: list[str] = []

    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        f = SECRETS / name
        if not f.exists():
            missing.append(name)
            return m.group(0)
        value = f.read_text(encoding="utf-8").strip()
        if not value or any(c.isspace() for c in value):
            sys.exit(f"secret {name} kosong atau mengandung spasi")
        return value

    rendered = re.sub(r"\{(redis_password_[a-z]+)\}", sub, text)
    if missing:
        sys.exit("secret belum ada: " + ", ".join(sorted(set(missing))))
    lines = [ln for ln in rendered.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    OUTPUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"ditulis: {OUTPUT} ({len(lines)} user)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
