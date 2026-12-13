from datetime import UTC, date, datetime

from app.core.dates import today_kst


def test_utc_1500_is_next_day_in_kst() -> None:
    assert today_kst(datetime(2026, 12, 31, 15, 0, tzinfo=UTC)) == date(2027, 1, 1)
    assert today_kst(datetime(2026, 12, 31, 14, 59, tzinfo=UTC)) == date(2026, 12, 31)
