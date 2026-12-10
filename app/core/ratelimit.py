"""요청 제한(슬라이딩 윈도우). key(IP·세션)는 메모리에서 제한 판단에만 쓰고 저장·로그하지 않는다.
(uvicorn access log의 클라이언트 주소는 core/logging.py가 가린다.)

프로세스 안에서만 센다(워커 1개·인스턴스 1개 전제, #54). 윈도우가 지나면 그 key의 기록은 지워
메모리가 늘지 않는다.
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
        self._last_sweep = clock()

    def allow(self, key: str) -> bool:
        """이 key의 요청을 받아도 되면 True(기록함), 한도를 넘었으면 False."""
        if self.retry_after(key) > 0:
            return False
        self.record(key)
        return True

    def retry_after(self, key: str) -> float:
        """기록하지 않고 확인만 한다. 지금 받아도 되면 0, 아니면 다시 받을 수 있을 때까지 남은 초.

        요청마다 그 key의 기록만 정리하고(O(한도)), 다른 key의 기록은 윈도우마다 한 번만 쓸어낸다.
        key가 많아도 요청 하나의 비용이 key 수에 비례해 늘지 않는다.
        """
        now = self._clock()
        if now - self._last_sweep >= self._period:
            self._sweep(now)
        hits = self._hits.get(key)
        if not hits:
            return 0.0
        while hits and now - hits[0] >= self._period:
            hits.popleft()
        if len(hits) < self._max_calls:
            return 0.0
        return self._period - (now - hits[0])

    def record(self, key: str) -> None:
        """요청 하나를 센다. 여러 제한을 함께 확인한 뒤 모두 통과했을 때만 부른다."""
        self._hits.setdefault(key, deque()).append(self._clock())

    def _sweep(self, now: float) -> None:
        """윈도우가 지난 기록을 지워 한 번 왔다 간 key가 메모리에 남지 않게 한다."""
        self._last_sweep = now
        for key in [k for k, h in self._hits.items() if not h or now - h[-1] >= self._period]:
            del self._hits[key]
