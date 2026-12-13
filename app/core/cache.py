"""프로세스 메모리 TTL 캐시. 만료·최대 개수를 넘으면 오래된 것부터 버린다.

예스24 도서 정보처럼 DB에 저장하면 안 되는 데이터를 화면 제공 범위에서만 잠깐 들고 있을 때 쓴다.
프로세스 안에서만 공유한다(인스턴스를 늘리면 인스턴스마다 따로 캐시한다, #54).
"""

import time
from collections.abc import Callable


class TTLCache[K, V]:
    def __init__(
        self,
        ttl_seconds: float,
        max_entries: int = 1000,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._ttl = ttl_seconds
        self._max = max_entries
        self._clock = clock
        self._data: dict[K, tuple[float, V]] = {}

    def get(self, key: K) -> V | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if self._clock() >= expires_at:
            del self._data[key]
            return None
        return value

    def set(self, key: K, value: V) -> None:
        self._data.pop(key, None)
        while len(self._data) >= self._max:
            self._data.pop(next(iter(self._data)))
        self._data[key] = (self._clock() + self._ttl, value)

    def clear(self) -> None:
        self._data.clear()
