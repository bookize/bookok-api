import pytest

from app.modules.kids.catalog import service


@pytest.fixture(autouse=True)
def _reset_caches():
    service.clear_caches()
    yield
    service.clear_caches()
