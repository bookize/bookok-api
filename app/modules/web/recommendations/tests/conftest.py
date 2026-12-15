import pytest

from app.modules.web.recommendations import router
from app.modules.web.recommendations.quota import RecommendQuota


@pytest.fixture(autouse=True)
def _fresh_quota(monkeypatch):
    """호출 제한은 프로세스 메모리에 남으므로 테스트마다 새로 만든다.

    제한을 보는 테스트가 아니면 넉넉하게 둔다.
    """
    monkeypatch.setattr(
        router,
        "_quota",
        RecommendQuota(per_key_daily=10_000, per_key_per_minute=10_000, global_daily=10_000),
    )
