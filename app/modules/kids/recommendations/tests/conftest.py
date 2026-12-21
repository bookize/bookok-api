import pytest

from app.modules.kids.recommendations import service


@pytest.fixture(autouse=True)
def _reset_caches():
    service.clear_caches()
    yield
    service.clear_caches()
