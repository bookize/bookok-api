import pytest

from app.features.books import router, service


@pytest.fixture(autouse=True)
def _reset_state():
    service.clear_caches()
    router._limiter._hits.clear()
    yield
    service.clear_caches()
    router._limiter._hits.clear()
