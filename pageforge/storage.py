"""Content-addressed inputs. User file names are metadata only."""

import hashlib
import os
import re
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO

from .queue import Rejected


@dataclass(frozen=True)
class Location:
    root: Path
    bucket: str = ""
    endpoint: str = ""


def client(storage: Location):
    import boto3
    from botocore.config import Config

    return closing(
        boto3.client(
            "s3",
            endpoint_url=storage.endpoint or None,
            config=Config(
                connect_timeout=4,
                read_timeout=10,
                retries={"max_attempts": 2},
                s3={"addressing_style": "path"},
            ),
        )
    )


def key(tenant, digest):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", tenant) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("invalid object reference")
    return f"inputs/{tenant}/{digest[:2]}/{digest}"


def save(storage: Location, tenant: str, source: BinaryIO, limit: int, *, preflight=None):
    storage.root.mkdir(parents=True, exist_ok=True)
    size = 0
    fingerprint = hashlib.sha256()
    with NamedTemporaryFile(dir=storage.root, delete=False) as f:
        temp = Path(f.name)
    try:
        with temp.open("wb") as f:
            while chunk := source.read(256 * 1024):
                size += len(chunk)
                if size > limit:
                    raise Rejected("upload_limit", 413)
                f.write(chunk)
                fingerprint.update(chunk)
            if not size:
                raise Rejected("empty_file", 422)
            f.flush()
            os.fsync(f.fileno())
        digest = fingerprint.hexdigest()
        if preflight is not None:
            preflight(digest)
        obj = key(tenant, digest)
        if storage.bucket:
            with temp.open("rb") as f, client(storage) as s3:
                s3.put_object(
                    Bucket=storage.bucket,
                    Key=obj,
                    Body=f,
                    ContentLength=size,
                    ContentType="application/octet-stream",
                )
        else:
            dest = storage.root / obj
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(temp, dest)
            except FileExistsError:
                if dest.stat().st_size != size:
                    raise OSError("object length mismatch") from None
        return digest, size
    finally:
        temp.unlink(missing_ok=True)


def _download(storage, obj, job, output):
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        with client(storage) as s3:
            res = s3.get_object(Bucket=storage.bucket, Key=obj)
            with closing(res["Body"]) as body:
                if res["ContentLength"] != job["size_bytes"]:
                    raise OSError("object length mismatch")
                for chunk in body.iter_chunks(256 * 1024):
                    output.write(chunk)
    except (BotoCoreError, ClientError) as exc:
        # A failed read is a storage failure, never a malformed document.
        raise OSError("object store unavailable") from exc


@contextmanager
def fetch(storage: Location, job):
    obj = key(job["tenant"], job["digest"])
    temp = None
    try:
        if storage.bucket:
            with NamedTemporaryFile(delete=False) as output:
                temp = Path(output.name)
                _download(storage, obj, job, output)
            path = temp
        else:
            path = storage.root / obj
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != job["digest"]:
                raise OSError("object mismatch")
        yield path
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
