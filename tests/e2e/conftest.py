"""E2E 공통 준비: 외부 HTTP 경계(정보나루·예스24·임베딩·LLM)만 가짜로 바꾸고 DB는 메모리 SQLite.

service·단계 함수·라우터·저장소는 실제 코드를 그대로 지난다(이슈 #33).
`upstream.down`에 소스 이름을 넣으면 그 소스가 장애처럼 응답한다.
"""

import asyncio
import json
import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import httpx2
import openai
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import db
from app.core.config import settings
from app.features.engagement import router as engagement_router
from app.features.engagement.ratelimit import RateLimiter as IpRateLimiter
from app.features.libraries import service as libraries_service
from app.features.recommendations import candidates
from app.integrations.data4library import client as data4library
from app.integrations.llm import client as llm_client
from app.integrations.yes24 import client as yes24
from app.main import app

FIXTURES = Path(data4library.__file__).parent / "fixtures"
FIRST_LIB = "111020"  # fixtures/libSrchByBook.json의 첫 도서관(bookExist.json: 대출 가능)

REASON = "고민과 맞닿은 이야기를 차분하게 풀어 주는 책입니다."


@dataclass
class Upstream:
    """장애로 응답할 소스(`data4library`·`yes24`·`embedding`·`llm`)와 호출 기록."""

    down: set[str] = field(default_factory=set)
    calls: Counter[str] = field(default_factory=Counter)


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _data4library_handler(upstream: Upstream):
    def handler(request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.rsplit("/", 1)[-1]
        upstream.calls[f"data4library/{endpoint}"] += 1
        if "data4library" in upstream.down:
            return httpx.Response(500, text="down")
        if endpoint == "loanItemSrch":
            return httpx.Response(200, json=_fixture("loanItemSrch_age30_kdc1.json"))
        if endpoint == "libSrchByBook":
            return httpx.Response(200, json=_fixture("libSrchByBook.json"))
        if endpoint == "bookExist":
            lib_code = request.url.params["libCode"]
            name = "bookExist.json" if lib_code == FIRST_LIB else "bookExist_on_loan.json"
            return httpx.Response(200, json=_fixture(name))
        return httpx.Response(404, text="unknown endpoint")

    return handler


def _yes24_handler(upstream: Upstream):
    def handler(request: httpx.Request) -> httpx.Response:
        upstream.calls["yes24"] += 1
        if "yes24" in upstream.down:
            return httpx.Response(500, text="down")
        isbn = request.url.params["query"]
        item = {
            "isbn13": isbn,
            "title": f"테스트 책 {isbn[-4:]}",
            "author": "홍길동 저",
            "publisher": "테스트출판",
            "pages": 200 + int(isbn[-3:]) % 150,
            "cover": f"https://image.example/goods/{isbn}/L",
            "link": f"https://www.example/product/goods/{isbn}",
            "adultYn": "N",
            "itemStatus": "판매중",
            "contentDetail": {
                "bookIntroduction": "삶의 방향을 고민하는 사람에게 건네는 이야기",
                "tableOfContents": "1부 시작\r\n2부 선택",
            },
        }
        body = {"success": True, "message": "성공", "data": {"items": [item]}}
        return httpx.Response(200, json=body)

    return handler


def _openai_handler(upstream: Upstream):
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path.endswith("/embeddings"):
            upstream.calls["embedding"] += 1
            if "embedding" in upstream.down:
                return httpx2.Response(400, json={"error": {"message": "down"}})
            # 0번(고민)과 책이 이루는 각도를 책 순서대로 키워 순위가 입력 순서와 같게 만든다.
            data = [
                {
                    "object": "embedding",
                    "index": i,
                    "embedding": [math.cos(i * 0.05), math.sin(i * 0.05)],
                }
                for i in range(len(body["input"]))
            ]
            return httpx2.Response(
                200,
                json={
                    "object": "list",
                    "model": body["model"],
                    "data": data,
                    "usage": {"prompt_tokens": 1, "total_tokens": 1},
                },
            )

        upstream.calls["llm"] += 1
        if "llm" in upstream.down:
            return httpx2.Response(400, json={"error": {"message": "down"}})
        asked = json.loads(body["messages"][1]["content"])["books"]
        content = json.dumps(
            {"reasons": [{"isbn13": b["isbn13"], "reason": REASON} for b in asked]},
            ensure_ascii=False,
        )
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    return handler


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> Upstream:
    state = Upstream()

    monkeypatch.setattr(settings, "data4library_key", "test-key")
    monkeypatch.setattr(settings, "yes24_key", "test-key")
    monkeypatch.setattr(settings, "ai_api_key", "sk-test-key")
    monkeypatch.setattr(settings, "ai_base_url", None)

    monkeypatch.setattr(
        data4library, "_transport", httpx.MockTransport(_data4library_handler(state))
    )
    monkeypatch.setattr(yes24, "_transport", httpx.MockTransport(_yes24_handler(state)))

    original_build = llm_client._build_client
    openai_handler = _openai_handler(state)

    def build(source, http_client=None):
        # 호출마다 새 HTTP 클라이언트를 끼운다(embed·chat_json이 쓰고 나서 닫는다).
        mock = openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(openai_handler))
        return original_build(source, http_client=mock)

    monkeypatch.setattr(llm_client, "_build_client", build)

    # 실제로 기다리거나 하루 캐시를 재사용하지 않게 한다.
    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(yes24, "_sleep", no_sleep)
    monkeypatch.setattr(yes24, "_limiter", yes24.RateLimiter(10_000, 1.05))
    monkeypatch.setattr(candidates, "_cache", {})
    monkeypatch.setattr(libraries_service, "_cache", {})
    monkeypatch.setattr(engagement_router, "_limiter", IpRateLimiter(10_000, 60.0))
    return state


@pytest.fixture
def sessionmaker(monkeypatch: pytest.MonkeyPatch) -> Iterator[async_sessionmaker]:
    engine = db.make_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    async def create_all() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)

    asyncio.run(create_all())
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "get_sessionmaker", lambda: maker)
    yield maker
    asyncio.run(engine.dispose())


@pytest.fixture
def client(upstream: Upstream, sessionmaker: async_sessionmaker) -> TestClient:
    return TestClient(app)


def rows(maker: async_sessionmaker, table: str) -> list[dict[str, Any]]:
    """테이블 전체를 읽는다(table은 테스트 코드가 고정한 이름만 쓴다)."""

    async def go() -> list[dict[str, Any]]:
        async with maker() as session:
            result = await session.execute(text(f"select * from {table}"))  # noqa: S608
            return [dict(r) for r in result.mappings()]

    return asyncio.run(go())
