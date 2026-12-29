"""Create a fresh per-deployment .env without overwriting an existing one."""

import os
import secrets
from pathlib import Path

path = Path(__file__).resolve().parents[1] / ".env"
if path.exists():
    raise SystemExit("Keeping existing .env")
with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
    for name in ("POSTGRES_PASSWORD", "TENANT_KEY"):
        f.write(name + "=" + secrets.token_hex(24) + "\n")
print("Created .env for the local Compose stack. Keep this file private.")
