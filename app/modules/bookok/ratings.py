"""평점 평균. 통계와 AI 인사이트가 같은 숫자를 보이게 한 곳에서 계산한다."""

from collections.abc import Sequence


def average_rating(ratings: Sequence[float]) -> float | None:
    """소수 1자리 반올림(0.05 이상 올림). 0.5 단위 평점의 2배는 정수라 정확히 계산한다."""
    if not ratings:
        return None
    doubled = sum(round(r * 2) for r in ratings)  # 평점 합계의 2배
    n = len(ratings)
    return ((10 * doubled + n) // (2 * n)) / 10
