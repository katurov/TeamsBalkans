import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

LIVE = bool(os.environ.get("FUSEKI_PASS") or os.environ.get("PB_LIVE"))


def pytest_collection_modifyitems(config, items):
    if LIVE:
        return
    skip = pytest.mark.skip(reason="no backend credentials (run inside the container on the server)")
    for it in items:
        if "live" in it.keywords:
            it.add_marker(skip)


@pytest.fixture(scope="session")
async def svc():
    from pb_mcp.config import get_settings
    from pb_mcp.service import Service
    s = Service(get_settings())
    await s.catalog.get()
    yield s
    await s.aclose()
