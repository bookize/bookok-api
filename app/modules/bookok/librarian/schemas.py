"""AI 사서 채팅 계약(`POST /api/v1/librarian/messages`, 이슈 #70, 책 카드는 #129).

서버는 대화를 저장하지 않는다. 앱이 최근 대화를 `history`로 보내고 서버는 그것으로 답한다.
요청 크기는 LLM 비용을 막으려고 제한한다(메시지 길이, 이전 대화 개수·길이). 내부 값은 snake_case,
API 스키마는 CamelModel이다. 응답의 `books`는 나중에 더한 필드라 모르는 앱 버전은 `content`만 쓴다.
"""

from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, Field

from app.core.schema import CamelModel

MESSAGE_MAX_LENGTH = 1000
HISTORY_MAX_COUNT = 20
HISTORY_ITEM_MAX_LENGTH = 2000
MAX_BOOKS = 3


def _strip(value: Any) -> Any:
    """문자열이면 앞뒤 공백을 자른다. 문자열이 아니면 그대로 두어 타입 검증이 거부한다."""
    return value.strip() if isinstance(value, str) else value


class ChatMessage(CamelModel):
    """이전 대화 한 줄. `user`는 회원이 보낸 말, `assistant`는 AI 사서의 이전 답이다."""

    role: Literal["user", "assistant"]
    content: Annotated[
        str,
        BeforeValidator(_strip),
        Field(min_length=1, max_length=HISTORY_ITEM_MAX_LENGTH),
    ]


class SendMessageRequest(CamelModel):
    message: Annotated[
        str,
        BeforeValidator(_strip),
        Field(
            min_length=1,
            max_length=MESSAGE_MAX_LENGTH,
            description=f"이번에 보내는 말(앞뒤 공백 제거 후 1~{MESSAGE_MAX_LENGTH}자)",
            examples=["요즘 책이 안 읽혀요"],
        ),
    ]
    history: list[ChatMessage] = Field(
        default_factory=list,
        max_length=HISTORY_MAX_COUNT,
        description=(
            f"이전 대화(오래된 것부터, 이번 `message`는 제외, 최대 {HISTORY_MAX_COUNT}개). "
            "서버가 최근 것만 골라 쓰므로 길면 앞쪽이 버려진다. 서버는 대화를 저장하지 않는다"
        ),
    )


class LibrarianBook(CamelModel):
    """AI 사서가 답에서 추천한 책. 예스24에서 찾은 성인 도서 중 AI가 고른 책만 낸다."""

    isbn13: str
    title: str
    author: str | None = Field(description="첫 저자. 모르면 null")
    publisher: str | None
    cover_url: str | None
    display_rating: float | None = Field(description="5점 만점 0.5 단위. 없으면 null")
    rating_source: Literal["yes24"] | None = Field(
        description="평점 출처. 지금은 예스24 평점만 쓴다. 평점이 없으면 null"
    )
    buy_url: str | None = Field(description="예스24 구매 링크(애드온 제휴, 없으면 일반 링크)")


class LibrarianReply(CamelModel):
    content: str = Field(description="AI 사서의 답(공백 포함 대략 400자 이내). 책 태그는 지운다")
    books: list[LibrarianBook] = Field(
        default_factory=list,
        description=(
            f"답에서 추천한 책, 최대 {MAX_BOOKS}권. "
            "책이 필요 없는 말이거나 찾지 못했으면 빈 목록이다. "
            "이 필드를 모르는 앱 버전은 `content`만 쓰면 된다"
        ),
    )
