"""임베딩·채팅 LLM API 클라이언트 (OpenAI SDK, OpenRouter 호환).

타임아웃 10초, 네트워크·일시 오류 시 1회 재시도 후 UpstreamUnavailable을 던진다.
입력 텍스트(고민 원문, 대화 내용), 응답 본문, API 키는 예외 메시지와 로그에 절대 남기지 않는다.
`chat_json`은 구조화 응답(추천 이유), `chat_text`는 일반 텍스트 응답(AI 사서 대화)이다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam
from openai.types.chat.completion_create_params import ResponseFormat

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

if TYPE_CHECKING:
    import httpx2

DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
DEFAULT_LLM_MODEL = "gpt-4o-mini"
TIMEOUT_SECONDS = 10.0
MAX_RETRIES = 1

log = logging.getLogger(__name__)
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)
# 이벤트 루프별 AsyncOpenAI 풀 재사용(FastAPI 단일 루프에서는 TLS 연결 재사용).
# 커넥션 풀이 루프를 강하게 참조하므로 약한 참조로는 해제되지 않는다. 그래서
# 닫힌 루프의 항목은 다음 호출 때 버리고, 앱 종료 시에는 aclose_clients()로 닫는다.
_loop_clients: dict[
    asyncio.AbstractEventLoop,
    dict[tuple[str, str | None, float, int], AsyncOpenAI],
] = {}


def _resolve_model(explicit: str | None, configured: str | None, fallback: str) -> str:
    candidate = explicit if explicit is not None else configured
    resolved = (candidate or "").strip()
    return resolved or fallback


def _get_client(
    source: Literal["embedding", "llm"],
    *,
    timeout: float = TIMEOUT_SECONDS,
    max_retries: int = MAX_RETRIES,
    http_client: httpx2.AsyncClient | None = None,
) -> AsyncOpenAI:
    api_key = (settings.ai_api_key or "").strip()
    if not api_key:
        raise UpstreamUnavailable(source, "missing_api_key")

    base_url = (settings.ai_base_url or "").strip() or None
    if http_client is not None:
        return AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            http_client=http_client,
        )

    loop = asyncio.get_running_loop()
    for stale in [other for other in _loop_clients if other.is_closed()]:
        # 닫힌 루프에서는 aclose()를 기다릴 수 없으니 참조만 끊는다
        del _loop_clients[stale]
    pool = _loop_clients.setdefault(loop, {})
    key = (api_key, base_url, timeout, max_retries)
    client = pool.get(key)
    if client is None:
        client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
        )
        pool[key] = client
    return client


async def aclose_clients() -> None:
    """현재 이벤트 루프에서 캐시한 클라이언트를 닫는다(앱 종료 훅에서 호출)."""
    pool = _loop_clients.pop(asyncio.get_running_loop(), {})
    for client in pool.values():
        await client.close()


def _strip_json_fences(raw: str) -> str:
    stripped = raw.strip()
    match = _JSON_FENCE_RE.match(stripped)
    return match.group(1).strip() if match else stripped


async def embed(
    texts: list[str],
    *,
    model: str | None = None,
    http_client: httpx2.AsyncClient | None = None,
) -> list[list[float]]:
    """텍스트 목록을 한 번에 임베딩해 입력과 같은 순서의 벡터 목록을 반환한다."""
    if not texts:
        return []

    resolved_model = _resolve_model(model, settings.embedding_model, DEFAULT_EMBEDDING_MODEL)
    client = _get_client("embedding", http_client=http_client)
    try:
        resp = await client.embeddings.create(model=resolved_model, input=texts)
        raw_data = resp.data
        if not isinstance(raw_data, list):
            log.warning("embedding_failed error=invalid_response")
            raise UpstreamUnavailable("embedding", "invalid_response")

        ordered = sorted(raw_data, key=lambda item: item.index)
        if [item.index for item in ordered] != list(range(len(texts))) or any(
            not item.embedding for item in ordered
        ):
            log.warning("embedding_failed error=invalid_response")
            raise UpstreamUnavailable("embedding", "invalid_response")

        return [list(item.embedding) for item in ordered]
    except UpstreamUnavailable:
        raise
    except Exception as exc:
        log.warning(
            "embedding_failed error=%s status=%s",
            type(exc).__name__,
            getattr(exc, "status_code", None),
        )
        raise UpstreamUnavailable("embedding", type(exc).__name__) from None


async def chat_json(
    system_prompt: str,
    user_prompt: str,
    *,
    json_schema: dict[str, Any] | None = None,
    schema_name: str = "response",
    model: str | None = None,
    temperature: float = 0.2,
    max_tokens: int = 600,
    timeout_seconds: float | None = None,
    max_retries: int | None = None,
    http_client: httpx2.AsyncClient | None = None,
) -> dict[str, Any]:
    """Chat Completions API로 JSON 객체 응답을 받아 dict로 반환한다."""
    resolved_model = _resolve_model(model, settings.llm_model, DEFAULT_LLM_MODEL)
    if json_schema is not None:
        response_format = cast(
            ResponseFormat,
            {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": json_schema,
                },
            },
        )
    else:
        response_format = cast(ResponseFormat, {"type": "json_object"})

    client = _get_client(
        "llm",
        timeout=TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds,
        max_retries=MAX_RETRIES if max_retries is None else max_retries,
        http_client=http_client,
    )
    try:
        resp = await client.chat.completions.create(
            model=resolved_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format=response_format,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        choices = resp.choices
        content = (
            choices[0].message.content
            if isinstance(choices, list) and choices and choices[0].message is not None
            else None
        )
    except UpstreamUnavailable:
        raise
    except Exception as exc:
        log.warning(
            "llm_failed error=%s status=%s",
            type(exc).__name__,
            getattr(exc, "status_code", None),
        )
        raise UpstreamUnavailable("llm", type(exc).__name__) from None

    if not isinstance(content, str) or not content.strip():
        log.warning("llm_failed error=invalid_json")
        raise UpstreamUnavailable("llm", "invalid_json")

    try:
        parsed = json.loads(_strip_json_fences(content))
    except json.JSONDecodeError:
        log.warning("llm_failed error=invalid_json")
        raise UpstreamUnavailable("llm", "invalid_json") from None

    if not isinstance(parsed, dict):
        log.warning("llm_failed error=invalid_json")
        raise UpstreamUnavailable("llm", "invalid_json")

    return parsed


class ChatTurn(TypedDict):
    """대화 한 줄. `system`은 규칙, `user`·`assistant`는 대화 내용이다."""

    role: Literal["system", "user", "assistant"]
    content: str


async def chat_text(
    messages: Sequence[ChatTurn],
    *,
    model: str | None = None,
    temperature: float = 0.5,
    max_tokens: int = 500,
    timeout_seconds: float | None = None,
    max_retries: int | None = None,
    http_client: httpx2.AsyncClient | None = None,
) -> str:
    """Chat Completions API로 일반 텍스트 응답을 받아 돌려준다(앞뒤 공백 제거).

    응답이 비어 있으면 UpstreamUnavailable이다. 대화 내용과 응답 본문은 로그에 남기지 않는다.
    """
    resolved_model = _resolve_model(model, settings.llm_model, DEFAULT_LLM_MODEL)
    client = _get_client(
        "llm",
        timeout=TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds,
        max_retries=MAX_RETRIES if max_retries is None else max_retries,
        http_client=http_client,
    )
    try:
        resp = await client.chat.completions.create(
            model=resolved_model,
            messages=cast(list[ChatCompletionMessageParam], list(messages)),
            temperature=temperature,
            max_tokens=max_tokens,
        )
        choices = resp.choices
        content = (
            choices[0].message.content
            if isinstance(choices, list) and choices and choices[0].message is not None
            else None
        )
    except UpstreamUnavailable:
        raise
    except Exception as exc:
        log.warning(
            "llm_failed error=%s status=%s",
            type(exc).__name__,
            getattr(exc, "status_code", None),
        )
        raise UpstreamUnavailable("llm", type(exc).__name__) from None

    if not isinstance(content, str) or not content.strip():
        log.warning("llm_failed error=empty_response")
        raise UpstreamUnavailable("llm", "empty_response")
    return content.strip()
