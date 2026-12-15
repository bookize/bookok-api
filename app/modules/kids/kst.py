"""키즈 독서 기록의 시각(`read_date`, timestamptz)과 한국 날짜 사이의 변환."""

from datetime import UTC, date, datetime, time

from app.core.dates import KST


def as_utc(value: datetime) -> datetime:
    """DB에서 읽은 시각. 테스트용 SQLite는 시간대 없이 UTC로 돌려주므로 UTC로 본다."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def kst_date(value: datetime) -> date:
    return as_utc(value).astimezone(KST).date()


def kst_day_start(day: date) -> datetime:
    """그 한국 날짜가 시작하는 시각(UTC). 날짜 범위 [시작, 다음 날 시작)으로 쓴다."""
    return datetime.combine(day, time.min, tzinfo=KST).astimezone(UTC)
