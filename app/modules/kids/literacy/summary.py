"""부모용 총평: 템플릿을 먼저 만들고, AI 총평이 오면 바꾼다(키즈 Edge와 같은 문구·조건).

- 아이 이름은 AI에 보내지 않는다. `{아이}`로 보내고 받은 뒤 서버에서 바꾼다
- AI는 5초 안에 답하지 않거나 실패하면 쓰지 않는다(재시도 없음). 80자 이하 응답도 버린다
- 총평과 점수, 이름은 로그에 남기지 않는다
"""

import re

from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm

from .prescriptions import area_label, prescription_for
from .scoring import norm_for

PLACEHOLDER = "{아이}"
TIMEOUT_SECONDS = 5.0
MIN_LENGTH = 80
_TAG = re.compile(r"<[^>]*>")

_SYSTEM = (
    "당신은 Book,ok의 아동 문해력 코칭 도우미입니다. 점검 결과를 바탕으로 부모님께 따뜻한 마크다운"
    " 코칭 리포트를 작성하세요. 아이의 이름은 알 수 없으니 반드시 '{아이}'라는 표기로만 지칭하세요."
    " 지문 1편·영역당 소수 문항 기반의 참고용 결과이므로 '또래 평균 대비' 같은 근거 없는"
    " 비교, 정확한 수준·등급 단정, 의학·발달 진단 표현은 쓰지 말고, 마지막에 참고용 점검"
    " 결과라는 점을 한 문장으로 덧붙이세요. HTML 태그와 링크는 쓰지 마세요."
)


def template(
    child_name: str,
    grade_level: int,
    passage_title: str,
    word_mode: bool,
    total: int,
    correct: int,
    weakest: str,
    strength: str,
) -> str:
    head = (
        f"### {child_name}의 문해력 점검 결과 ({norm_for(grade_level).label})\n\n"
        f"**'{passage_title}'** {'지문과 낱말 퀴즈를 합해' if word_mode else '지문을 읽고'}"
        f" {total}문항 중 **{correct}문항**을 맞혔어요.\n\n"
    )
    if weakest == "balanced":
        if correct == total:
            body = (
                "- **🌟 이번 결과**: 모든 영역의 문항을 맞혔어요."
                " 한 단계 높은 지문에도 도전해 보세요.\n"
            )
        elif correct == 0:
            body = (
                "- **🌱 이번 결과**: 이번 지문은 조금 어려웠을 수 있어요."
                " 아이가 좋아하는 짧은 글부터 함께 읽어 보세요.\n"
            )
        else:
            body = "- **이번 결과**: 영역별 차이가 뚜렷하지 않았어요.\n"
    else:
        body = (
            f"- **🌟 상대적으로 잘한 영역 — {area_label(strength)}**\n"
            f"- **🌱 더 살펴볼 영역 — {area_label(weakest)}**:"
            f" {prescription_for(weakest).coaching_tip}\n"
        )
    return (
        head
        + body
        + "\n> 지문 1편, 영역당 문항 수가 적은 참고용 점검이에요. 전문적인 진단이 아니며, 여러 번"
        " 반복해 추이를 살펴보세요."
    )


async def ai_summary(
    child_name: str,
    grade_level: int,
    passage_title: str,
    passage_genre: str,
    word_count: int,
    total: int,
    correct: int,
    area_scores: dict[str, int | None],
    weakest: str,
    strength: str,
) -> str | None:
    """AI 총평. 쓰지 못하면 None(템플릿을 쓴다)."""

    def score(area: str) -> int:
        return area_scores.get(area) or 0

    user = (
        f"대상: {PLACEHOLDER} ({norm_for(grade_level).label})\n"
        f'읽은 지문: "{passage_title}" ({passage_genre}, {word_count}어절)\n'
        f"문항 결과: {total}문항 중 {correct}문항 정답\n"
        f"영역별 정답률: 어휘력 {score('vocabulary')}%, 사실적 이해 {score('factual')}%,"
        f" 추론적 이해 {score('inferential')}%, 비판적 이해 {score('critical')}%\n"
        f"상대적으로 잘한 영역: {area_label(strength)}, 더 살펴볼 영역: {area_label(weakest)}\n\n"
        "400~550자 내외의 마크다운 리포트를 작성하세요:\n"
        f"1. ### 📊 {PLACEHOLDER}의 문해력 점검 총평\n"
        "2. **🌟 잘한 점**\n"
        "3. **🌱 가정에서 해볼 수 있는 독서 지도 팁** (실천 팁 2가지 글머리 기호)"
    )
    try:
        content = await llm.chat_text(
            [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}],
            temperature=0.5,
            max_tokens=650,
            timeout_seconds=TIMEOUT_SECONDS,
            max_retries=0,
        )
    except UpstreamUnavailable:
        return None
    if len(content) <= MIN_LENGTH:
        return None
    return _TAG.sub("", content).replace(PLACEHOLDER, child_name)
