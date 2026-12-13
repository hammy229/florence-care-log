import os

os.environ["FLORENCE_BACKGROUND"] = "0"
os.environ["FLORENCE_MULTI"] = "0"  # tests share one in-memory family unless a test turns this on
os.environ.pop("ANTHROPIC_API_KEY", None)

from datetime import datetime  # noqa: E402

import pytest  # noqa: E402

from florence import clock, db  # noqa: E402


@pytest.fixture()
def fresh():
    db.connect(":memory:")
    clock.set_now(datetime.fromisoformat("2026-11-23T23:10:00-06:00"))
    yield
    clock.set_now(None)


@pytest.fixture()
def client(fresh):
    from fastapi.testclient import TestClient

    from florence import server

    return TestClient(server.app)
