import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from pageforge.database import Database


@pytest.fixture
def db(tmp_path: Path):
    dsn = os.environ.get("TEST_DATABASE_URL", "")
    if dsn and urlsplit(dsn).path != "/pages_test":
        raise ValueError("Dedicated test database required")
    db = Database(dsn, tmp_path)
    try:
        if dsn:
            with db.tx() as tx:
                for table in "pf_job pf_tenant".split():
                    tx.execute("DELETE FROM " + table)
        yield db
    finally:
        db.close()
