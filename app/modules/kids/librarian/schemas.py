"""키즈 AI 사서 채팅·고민 상담 API 스키마(/api/v1/kids/librarian/messages, .../consult).

서버는 대화를 저장하지 않는다. 앱이 최근 대화를 `history`로 보낸다. 요청 크기는 LLM 비용을 막으려고
제한한다(키즈 Edge `chat`과 같은 값: 메시지 1000자, 이전 대화 10개).
"""

from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, Field

from app.core.schema import CamelModel

MESSAGE_MAX_LENGTH = 1000
HISTORY_MAX_COUNT = 10


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


Text = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=MESSAGE_MAX_LENGTH)]


class KidsChatMessage(CamelModel):
    """이전 대화 한 줄. `user`는 회원이 보낸 말, `assistant`는 AI 사서의 이전 답이다."""

    role: Literal["user", "assistant"]
    content: Text


class KidsLibrarianRequest(CamelModel):
    message: Text = Field(description="이번에 보내는 말(앞뒤 공백 제거 후 1~1000자)")
    history: list[KidsChatMessage] = Field(
        default_factory=list,
        max_length=HISTORY_MAX_COUNT,
        description="이전 대화(오래된 것부터, 이번 `message` 제외, 최대 10개)",
    )


class KidsConsultRequest(CamelModel):
    question: Text = Field(description="부모님의 독서 고민(앞뒤 공백 제거 후 1~1000자)")


class KidsRecommendedBook(CamelModel):
    """추천 도서. 예스24에서 찾은 키즈 분류 도서 중 AI가 고른 책만 내린다(지어낸 책 없음)."""

    isbn13: str
    title: str
    author: str | None = Field(description="첫 저자. 모르면 null")
    publisher: str | None
    cover_url: str | None
    rating: float | None = Field(description="5점 만점 0.5 단위. 없으면 null")
    buy_url: str | None = Field(
        description="예스24 구매 링크(애드온 제휴, 없으면 일반 링크). 앱은 보호자 확인 뒤 연다"
    )


class KidsLibrarianReply(CamelModel):
    reply: str = Field(description="AI의 답(마크다운). 추천 도서 태그는 지운다")
    books: list[KidsRecommendedBook] = Field(description="답에서 추천한 책, 최대 3권")
