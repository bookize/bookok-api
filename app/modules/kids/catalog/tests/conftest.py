import pytest

from app.core.ratelimit import UserLimit
from app.modules.kids.catalog import router, service


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    service.clear_caches()
    monkeypatch.setattr(router, "_limiter", UserLimit(60, 60.0))
    yield
    service.clear_caches()
