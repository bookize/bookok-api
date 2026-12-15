"""5단계 explain() 및 verify_reason() 단위 테스트."""

import asyncio

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client
from app.modules.web.recommendations import explain as explain_module
from app.modules.web.recommendations.explain import (
    MIN_RELEVANCE_SCORE,
    TEMPLATE_REASON,
    explain,
    verify_reason,
)
from app.modules.web.recommendations.schemas import Book, Pick


def _make_pick(
    idx: int,
    *,
    title: str | None = None,
    author: str = "홍저자",
    publisher: str = "마음출판사",
    intro: str | None = "직장 내 관계와 커리어 전환에서 흔들리는 마음을 다루는 책입니다.",
    toc: str | None = "1장 나를 돌아보기 2장 새로운 선택",
    pages: int | None = 248,
    score: float | None = 0.85,
) -> Pick:
    return Pick(
        book=Book(
            isbn13=f"9791100000{idx:03d}",
            title=title if title is not None else f"커리어의 기술 {idx}",
            author=author,
            publisher=publisher,
            cover_url=f"https://example.com/{idx}.jpg",
            buy_url=f"https://example.com/{idx}",
            intro=intro,
            toc=toc,
            pages=pages,
            loan_count=100 - idx,
        ),
        score=score,
    )


def test_explain_preserves_pick_order_even_when_llm_reorders(monkeypatch):
    picks = [_make_pick(0), _make_pick(1), _make_pick(2)]

    async def fake_chat_json(*args, **kwargs):
        return {
            "reasons": [
                {
                    "isbn13": picks[2].book.isbn13,
                    "reason": "커리어 전환 앞에서 흔들리는 마음을 정리하는 데 도움이 됩니다.",
                },
                {
                    "isbn13": picks[0].book.isbn13,
                    "reason": "직장 내 관계와 새로운 선택을 고민할 때 차분히 읽기 좋습니다.",
                },
                {
                    "isbn13": picks[1].book.isbn13,
                    "reason": "나를 돌아보며 다음 단계의 방향을 세우는 데 길잡이가 됩니다.",
                },
            ]
        }

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    reasons = asyncio.run(explain("이직을 고민 중입니다", picks))
    assert [r.isbn13 for r in reasons] == [p.book.isbn13 for p in picks]
    assert all(r.type == "llm" for r in reasons)
    assert reasons[0].text == "직장 내 관계와 새로운 선택을 고민할 때 차분히 읽기 좋습니다."


def test_explain_falls_back_to_template_only_for_missing_or_invalid_books(monkeypatch):
    picks = [_make_pick(0), _make_pick(1), _make_pick(2)]

    async def fake_chat_json(*args, **kwargs):
        return {
            "reasons": [
                {
                    "isbn13": picks[0].book.isbn13,
                    "reason": "커리어 전환과 관계 고민을 차분히 정리하도록 돕는 책입니다.",
                },
                {
                    "isbn13": picks[1].book.isbn13,
                    "reason": "하버드대학교 연구에서도 검증된 베스트셀러라서 추천합니다.",
                },
                # picks[2] 누락
            ]
        }

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    reasons = asyncio.run(explain("이직을 고민 중입니다", picks))
    assert [r.isbn13 for r in reasons] == [p.book.isbn13 for p in picks]
    assert reasons[0].type == "llm"
    assert reasons[1].type == "template"
    assert reasons[1].text == TEMPLATE_REASON
    assert reasons[2].type == "template"
    assert reasons[2].text == TEMPLATE_REASON


@pytest.mark.parametrize(
    "bad_reason",
    [
        "누적 100만 부가 팔린 책이라 고민 해결에 큰 도움이 됩니다.",
        "2024년에 출간되어 최근 독자들에게 많은 공감을 얻고 있습니다.",
        "30대 직장인이라면 이직 전에 꼭 읽어봐야 할 입문서입니다.",
        "Harvard 연구 결과를 바탕으로 일의 본질을 설명해 줍니다.",
        "MBTI 유형별로 직무 적성을 파악해 보는 데 도움이 됩니다.",
        "『아몬드』처럼 감정의 결을 섬세하게 따라가며 마음을 어루만집니다.",
        "하버드대학교 심리학과에서 주목한 인간관계의 원칙을 다룹니다.",
        "노벨문학상 수상 작가의 깊이 있는 통찰을 만날 수 있습니다.",
        "오랜 기간 사랑받아 온 대표 스테디셀러로 입문자에게 알맞습니다.",
        "김철수 교수가 강조한 마음 관리 방법을 쉽게 풀어낸 책입니다.",
        "박철수 저자가 들려주는 직장 내 고민 해결 방법을 담았습니다.",
        "'해리포터'는 마음을 따뜻하게 해주는 직장 스트레스 해소 책입니다.",
        "<해리포터>처럼 깊은 여운을 남기며 일상을 돌아보게 합니다.",
        "이 책은 운동법을 소개하지만, 재정 관리와는 관련이 적어 추천하지 않습니다.",
        "이 책은 집중력 회복을 다루지만, 수면 관리에 직접적인 도움을 주지는 않습니다.",
        # 2026-12-01 실측에서 통과했던 부정 이유
        "이 책은 집중력과 루틴 설계에 관한 내용으로, 월급 관리와 직접적인 연관은 적지만 "
        "자기 관리에 대한 통찰을 제공합니다.",
        "이 책은 중장년층을 위한 운동법을 다루고 있어, 개발자로서의 취업 준비와는 "
        "직접적인 연관성이 적습니다.",
        "이 책은 두려움을 극복하고 커리어를 전환하는 방법을 다루고 있으나, 글쓰기와 "
        "관련된 내용은 포함되어 있지 않습니다.",
        "짧아서 탈락",
        "가" * 301,
    ],
)
def test_verify_reason_rejects_ungrounded_claims_and_bad_lengths(bad_reason):
    pick = _make_pick(0)
    assert verify_reason(bad_reason, "이직을 고민 중입니다", pick.book) is False


def test_verify_reason_allows_grounded_numbers_and_entities():
    pick = _make_pick(
        0,
        title="MBTI와 1,000일의 기록",
        author="김영하",
        intro="『살인자의 기억법』을 쓴 김영하가 Harvard 강연에서 나눈 2023년 이야기를 담았습니다.",
        pages=248,
    )
    reason = (
        "1000일의 고민과 2023년 Harvard 강연, 248쪽 분량 구성이 "
        "김영하 작가의 시선으로 현재 상황을 돌아보게 합니다."
    )
    assert verify_reason(reason, "MBTI 관련 진로를 3년째 고민 중입니다", pick.book) is True


def test_verify_reason_supports_escaped_korean_title_and_yes24_author_format():
    pick = _make_pick(
        0,
        title="나미야 잡화점의 기적",
        author="히가시노 게이고 저 / 양윤옥 역",
        intro="손원평 작가의 &lt;아몬드&gt;와 함께 많이 언급되는 따뜻한&nbsp;장편소설입니다.",
    )
    reason = (
        "히가시노 게이고 작가의 서사와 『아몬드』와 나란히 언급되는 따뜻한 온기가 위로를 줍니다."
    )
    assert verify_reason(reason, "지친 마음에 위로가 필요해요", pick.book) is True


def test_explain_never_raises_when_llm_fails(monkeypatch):
    picks = [_make_pick(0), _make_pick(1)]

    async def broken_upstream(*args, **kwargs):
        raise UpstreamUnavailable("llm", "APITimeoutError")

    monkeypatch.setattr(llm_client, "chat_json", broken_upstream)
    reasons = asyncio.run(explain("고민", picks))
    assert [(r.isbn13, r.type, r.text) for r in reasons] == [
        (picks[0].book.isbn13, "template", TEMPLATE_REASON),
        (picks[1].book.isbn13, "template", TEMPLATE_REASON),
    ]

    async def broken_runtime(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(llm_client, "chat_json", broken_runtime)
    reasons2 = asyncio.run(explain("고민", picks))
    assert all(r.type == "template" for r in reasons2)


def test_explain_skips_llm_when_score_is_none_or_picks_empty(monkeypatch):
    called = 0

    async def fake_chat_json(*args, **kwargs):
        nonlocal called
        called += 1
        return {"reasons": []}

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    assert asyncio.run(explain("고민", [])) == []
    assert called == 0

    loan_picks = [_make_pick(0, score=None), _make_pick(1, score=None)]
    reasons = asyncio.run(explain("고민", loan_picks))
    assert called == 0
    assert [(r.isbn13, r.type, r.text) for r in reasons] == [
        (loan_picks[0].book.isbn13, "template", TEMPLATE_REASON),
        (loan_picks[1].book.isbn13, "template", TEMPLATE_REASON),
    ]


def test_explain_does_not_log_concern(monkeypatch, caplog):
    secret_concern = "로그에 절대 남으면 안 되는 고민 원문"
    picks = [_make_pick(0)]

    async def broken(*args, **kwargs):
        raise UpstreamUnavailable("llm", "error")

    monkeypatch.setattr(llm_client, "chat_json", broken)
    with caplog.at_level("DEBUG"):
        asyncio.run(explain(secret_concern, picks))

    assert secret_concern not in caplog.text
    assert explain_module.TEMPLATE_REASON == TEMPLATE_REASON


def test_verify_reason_allows_common_non_person_modifiers():
    pick = _make_pick(0)
    for good_reason in (
        "정신과 전문의 시선처럼 직장 내 마음의 거리를 차분히 다룹니다.",
        "고대 철학자 사유를 떠올리게 하듯 커리어 전환의 기준을 짚습니다.",
        "따뜻한 작가 문체로 직장 내 관계에서 지친 마음을 다독여 줍니다.",
    ):
        assert verify_reason(good_reason, "직장 내 관계와 이직이 고민입니다", pick.book) is True


def test_explain_handles_mixed_score_none_and_malformed_llm_payloads(monkeypatch):
    picks = [_make_pick(0, score=0.9), _make_pick(1, score=None), _make_pick(2, score=0.7)]
    captured_prompts: list[str] = []

    async def fake_chat_json(sys_prompt: str, user_prompt: str, **kwargs):
        captured_prompts.append(user_prompt)
        return {
            "reasons": [
                {
                    "isbn13": picks[0].book.isbn13,
                    "reason": "첫 번째 책의 커리어 전환 가이드가 이직 고민에 도움이 됩니다.",
                },
                {
                    "isbn13": picks[0].book.isbn13,  # 중복 ISBN (무시되어야 함)
                    "reason": "중복 항목으로 무시되는 문장입니다. 무시되어야 합니다.",
                },
                {"isbn13": "9799999999999", "reason": "목록에 없는 ISBN입니다."},
                "invalid-item",
                {
                    "isbn13": picks[2].book.isbn13,
                    "reason": "세 번째 책이 흔들리는 마음을 정리하는 데 길잡이가 됩니다.",
                },
            ]
        }

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    reasons = asyncio.run(explain("이직 고민", picks))
    assert len(captured_prompts) == 1
    assert picks[1].book.isbn13 not in captured_prompts[0]
    assert [(r.isbn13, r.type) for r in reasons] == [
        (picks[0].book.isbn13, "llm"),
        (picks[1].book.isbn13, "template"),
        (picks[2].book.isbn13, "llm"),
    ]
    assert reasons[0].text == "첫 번째 책의 커리어 전환 가이드가 이직 고민에 도움이 됩니다."

    async def non_list_reasons(*args, **kwargs):
        return {"reasons": "not-a-list"}

    monkeypatch.setattr(llm_client, "chat_json", non_list_reasons)
    fallback_reasons = asyncio.run(explain("이직 고민", picks))
    assert all(r.type == "template" for r in fallback_reasons)


def test_explain_uses_template_below_relevance_floor(monkeypatch):
    low = _make_pick(1, score=MIN_RELEVANCE_SCORE - 0.01)
    picks = [_make_pick(0, score=MIN_RELEVANCE_SCORE), low]
    sent: list[str] = []

    async def fake_chat_json(system_prompt, user_prompt, **kwargs):
        sent.append(user_prompt)
        return {
            "reasons": [
                {
                    "isbn13": p.book.isbn13,
                    "reason": "직장 내 관계와 새로운 선택을 고민할 때 차분히 읽기 좋습니다.",
                }
                for p in picks
            ]
        }

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    reasons = asyncio.run(explain("이직 고민", picks))
    assert [r.type for r in reasons] == ["llm", "template"]
    assert low.book.isbn13 not in sent[0]  # 하한 미만 책은 LLM에 보내지 않는다


def test_explain_preserves_angle_brackets_in_concern(monkeypatch):
    picks = [_make_pick(0, score=0.9)]
    captured_prompts: list[str] = []

    async def fake_chat_json(system_prompt: str, user_prompt: str, **kwargs):
        captured_prompts.append(user_prompt)
        return {
            "reasons": [
                {
                    "isbn13": picks[0].book.isbn13,
                    "reason": "커리어 전환과 직장 내 선택을 차분히 짚어 주는 책입니다.",
                }
            ]
        }

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    reasons = asyncio.run(explain("  A<B   그리고\nC>D  ", picks))
    assert len(captured_prompts) == 1
    assert '"concern": "A<B 그리고 C>D"' in captured_prompts[0]
    assert reasons[0].type == "llm"
