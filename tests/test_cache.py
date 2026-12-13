from app.core.cache import TTLCache


def test_expires_after_ttl() -> None:
    now = [0.0]
    cache: TTLCache[str, int] = TTLCache(10, clock=lambda: now[0])
    cache.set("a", 1)
    now[0] = 9.9
    assert cache.get("a") == 1
    now[0] = 10.0
    assert cache.get("a") is None


def test_evicts_oldest_when_full() -> None:
    cache: TTLCache[str, int] = TTLCache(10, max_entries=2)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.set("c", 3)
    assert cache.get("a") is None
    assert (cache.get("b"), cache.get("c")) == (2, 3)


def test_set_again_refreshes_order_and_value() -> None:
    cache: TTLCache[str, int] = TTLCache(10, max_entries=2)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.set("a", 11)
    cache.set("c", 3)  # 가장 오래된 b가 밀려난다
    assert cache.get("b") is None
    assert cache.get("a") == 11
