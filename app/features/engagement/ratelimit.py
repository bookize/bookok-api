"""IP 기준 요청 제한(슬라이딩 윈도우). IP는 메모리에서 제한 판단에만 쓰고 저장·로그하지 않는다.

프로세스 안에서만 센다(워커 1개 전제). 윈도우가 지나면 그 IP의 기록은 지워 메모리가 늘지 않는다.
"""

import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    def __init__(
        self, max_calls: int, period: float, *, clock: Callable[[], float] = time.monotonic
    ):
        self._max_calls = max_calls
        self._period = period
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        """이 key의 요청을 받아도 되면 True(기록함), 한도를 넘었으면 False."""
        now = self._clock()
        self._prune(now)
        hits = self._hits.setdefault(key, deque())
        if len(hits) >= self._max_calls:
            return False
        hits.append(now)
        return True

    def _prune(self, now: float) -> None:
        for key in [k for k, h in self._hits.items() if not h or now - h[-1] >= self._period]:
            del self._hits[key]
        for hits in self._hits.values():
            while hits and now - hits[0] >= self._period:
                hits.popleft()
