"""한국 달력 날짜. 독서 기록은 시간 없이 KST 날짜만 저장한다."""

from datetime import UTC, date, datetime, timedelta, timezone

# KST는 일광절약시간이 없는 UTC+9라 tzdata 없이 고정 오프셋으로 충분하다.
KST = timezone(timedelta(hours=9))


def today_kst(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(KST).date()
