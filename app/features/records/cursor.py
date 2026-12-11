"""목록 커서: (read_date DESC, id DESC) 키셋 페이지네이션의 마지막 항목을 base64url로 감싼다."""

import base64
import binascii
from datetime import date
from uuid import UUID


class InvalidCursor(ValueError):
    pass


def encode_cursor(read_date: date, record_id: UUID) -> str:
    raw = f"{read_date.isoformat()}|{record_id}".encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode_cursor(cursor: str) -> tuple[date, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        text = base64.urlsafe_b64decode(padded).decode()
        raw_date, raw_id = text.split("|")
        if len(raw_date) != 10:
            raise ValueError
        return date.fromisoformat(raw_date), UUID(raw_id)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise InvalidCursor("잘못된 커서입니다.") from exc
