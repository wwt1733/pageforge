"""Exercise the S3 adapter over HTTP against a disposable loopback Moto server."""

import io
import logging
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from unittest.mock import patch

from moto.server import ThreadedMotoServer

from pageforge.storage import Location, client, fetch, key, save


def verify(loc):
    with client(loc) as s3:
        s3.create_bucket(Bucket=loc.bucket)
    digest, size = save(loc, "acme", io.BytesIO(b"order"), 512)
    job = {"tenant": "acme", "digest": digest, "size_bytes": size}
    with fetch(loc, job) as path:
        assert path.read_bytes() == b"order"
    assert not path.exists()
    with client(loc) as s3:
        s3.put_object(Bucket=loc.bucket, Key=key("acme", digest), Body=b"wrong")
    for tenant, reason in (("acme", "object mismatch"), ("other", "object store unavailable")):
        try:
            with fetch(loc, {**job, "tenant": tenant}):
                raise AssertionError("unverified input reached the parser")
        except OSError as err:
            assert str(err) == reason
    print(
        "S3 PUT/GET, digest check, tenant isolation, missing object and temporary file cleanup passed"
    )


def main():
    secret = token_hex(20)
    settings = {
        "AWS_ACCESS_KEY_ID": "localonly",
        "AWS_SECRET_ACCESS_KEY": secret,
        "AWS_DEFAULT_REGION": "us-east-1",
        "NO_PROXY": "127.0.0.1",
        "AWS_SESSION_TOKEN": "",
    }
    with patch.dict(os.environ, settings), TemporaryDirectory() as temp:
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
        server.start()
        try:
            host, port = server.get_host_and_port()
            assert host == "127.0.0.1"
            endpoint = f"http://{host}:{port}"
            verify(Location(Path(temp), "pageforge-test", endpoint))
        finally:
            server.stop()


if __name__ == "__main__":
    main()
