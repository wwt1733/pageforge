import os
from dataclasses import dataclass, field
from pathlib import Path

from .queue import Limits
from .storage import Location


@dataclass
class Settings:
    root: Path
    dsn: str = field(default="", repr=False)
    keys: str = field(default="", repr=False)
    host: str = "127.0.0.1"
    workers: int = 2
    timeout: float = 120
    limits: Limits = field(default_factory=Limits)
    max_bytes: int = 20 * 1024 * 1024
    bucket: str = ""
    endpoint: str = ""
    enabled_ocr: bool = False

    @property
    def storage(self):
        return Location(self.root, self.bucket, self.endpoint)

    @classmethod
    def from_env(cls):
        g = os.getenv
        return cls(
            root=Path(g("DATA_DIR", "var")).resolve(),
            dsn=g("DATABASE_URL", ""),
            keys=g("TENANT_KEYS", ""),
            host=g("BIND_ADDRESS", "127.0.0.1"),
            workers=int(g("WORKERS", "2")),
            timeout=float(g("JOB_TIMEOUT", "120")),
            limits=Limits(
                int(g("CAPACITY", "48")),
                int(g("PARALLEL_PER_TENANT", "2")),
                int(g("LEASE_MS", "15000")),
                int(g("MAX_ATTEMPTS", "3")),
            ),
            max_bytes=int(g("MAX_UPLOAD_MB", "20")) * 1024 * 1024,
            bucket=g("S3_BUCKET", ""),
            endpoint=g("S3_ENDPOINT", ""),
            enabled_ocr=g("ENABLE_OCR", "0") == "1",
        )
