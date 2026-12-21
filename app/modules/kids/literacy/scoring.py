"""문해력 점검 채점 규칙(키즈 Edge `literacy-test/scoring.ts` 이전, `SCORING_VERSION` 2).

외부 의존성 없는 순수 함수다. 보기 섞기·낱말 문항 선택은 세션 nonce로 결정되어, 출제(시작)와
채점(제출)이 같은 입력이면 같은 결과를 낸다. JS 원본과 같은 수를 내도록 32비트 연산을 흉내 낸다
(해시는 UTF-16 코드 단위 기준). 반올림은 JS `Math.round`와 같게 0.5를 올린다.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

SCORING_VERSION = 2

QUESTION_AREAS: tuple[str, ...] = ("vocabulary", "factual", "inferential", "critical")
AREA_LABELS: dict[str, str] = {
    "vocabulary": "어휘력",
    "factual": "사실적 이해",
    "inferential": "추론적 이해",
    "critical": "비판적 이해",
    "fluency": "읽기 속도",
    "balanced": "고른 영역",
}
WORD_QUESTION_TYPES: tuple[str, ...] = (
    "cloze",
    "synonym",
    "antonym",
    "meaning",
    "spelling",
    "odd_one_out",
)

MAX_QUESTIONS_PER_AREA = 3  # 한 번의 점검에서 영역별로 출제하는 최대 문항 수
WORD_QUIZ_COUNT = 6  # 한 번의 점검에서 출제하는 낱말 문항 수
MIN_WORD_POOL = 6  # 학년별 검수 완료 낱말 문항이 이보다 적으면 지문 어휘 문항을 쓴다
UNANSWERED = -1  # 미응답·모르겠어요


@dataclass(frozen=True)
class GradeNorm:
    """학년별 참고 읽기 속도(어절/분). 공식 규준이 아닌 자체 설정값이라 '참고'로만 쓴다."""

    target_wpm: int
    min_wpm: int
    max_wpm: int
    label: str


GRADE_WPM_NORMS: dict[int, GradeNorm] = {
    0: GradeNorm(65, 25, 160, "유아 (5~6세)"),
    1: GradeNorm(105, 45, 220, "초등 1학년"),
    2: GradeNorm(135, 60, 260, "초등 2학년"),
    3: GradeNorm(165, 75, 300, "초등 3학년"),
    4: GradeNorm(195, 90, 340, "초등 4학년"),
    5: GradeNorm(225, 105, 380, "초등 5학년"),
    6: GradeNorm(250, 120, 420, "초등 6학년"),
}


def norm_for(grade_level: int) -> GradeNorm:
    return GRADE_WPM_NORMS.get(grade_level, GRADE_WPM_NORMS[2])


def js_round(value: float) -> int:
    return math.floor(value + 0.5)


# ---- 결정적 난수(JS 원본과 같은 수) ----

_MASK = 0xFFFFFFFF


def _imul(a: int, b: int) -> int:
    return (a * b) & _MASK


def _signed(x: int) -> int:
    x &= _MASK
    return x - 0x1_0000_0000 if x & 0x8000_0000 else x


def hash_seed(seed: str) -> int:
    """FNV-1a 32비트. JS `charCodeAt`처럼 UTF-16 코드 단위로 센다."""
    h = 0x811C9DC5
    data = seed.encode("utf-16-le")
    for i in range(0, len(data), 2):
        h ^= data[i] | (data[i + 1] << 8)
        h = _imul(h, 0x01000193)
    return h


def _mulberry32(seed: int):
    state = _signed(seed)

    def rand() -> float:
        nonlocal state
        state = _signed(state + 0x6D2B79F5)
        a = state & _MASK
        t = _imul(a ^ (a >> 15), 1 | a)
        t = ((t + _imul(t ^ (t >> 7), 61 | t)) & _MASK) ^ t
        return ((t ^ (t >> 14)) & _MASK) / 4294967296

    return rand


def option_order(nonce: str, question_id: str, option_count: int) -> list[int]:
    """세션 nonce + 문항 id로 정해지는 보기 순서. shuffled[i] = original[order[i]]."""
    order = list(range(option_count))
    rand = _mulberry32(hash_seed(f"{nonce}|{question_id}"))
    for i in range(len(order) - 1, 0, -1):
        j = math.floor(rand() * (i + 1))
        order[i], order[j] = order[j], order[i]
    return order


# ---- 출제 ----


@dataclass(frozen=True)
class Question:
    """검수된 문항. 지문 문항은 `question_type`이 passage, 낱말 문항은 그 유형이다."""

    id: str
    area: str
    question: str
    options: list[str]
    correct_answer: int
    explanation: str
    evidence: str = ""
    item_order: int = 0
    question_type: str = "passage"


def select_served_questions(
    questions: Sequence[Question], per_area: int = MAX_QUESTIONS_PER_AREA
) -> list[Question]:
    """영역 순서 → item_order 순으로 영역당 최대 per_area개. 출제와 채점이 같은 함수를 쓴다."""
    served: list[Question] = []
    for area in QUESTION_AREAS:
        in_area = sorted(
            (q for q in questions if q.area == area), key=lambda q: (q.item_order, q.id)
        )
        served.extend(in_area[:per_area])
    return served


def served_passage_questions(questions: Sequence[Question], word_mode: bool) -> list[Question]:
    """낱말 퀴즈가 어휘 영역을 대신하면 지문 문항에서 어휘 영역은 출제·채점하지 않는다."""
    served = select_served_questions(questions)
    return [q for q in served if q.area != "vocabulary"] if word_mode else served


def covers_all_areas(questions: Sequence[Question], word_mode: bool) -> bool:
    areas = [a for a in QUESTION_AREAS if not (word_mode and a == "vocabulary")]
    return all(any(q.area == a for q in questions) for a in areas)


def pick_word_questions(
    pool: Sequence[Question], nonce: str, count: int = WORD_QUIZ_COUNT
) -> list[Question]:
    """nonce로 정해지는 낱말 문항 선택. 유형이 겹치지 않게 한 유형씩 고른 뒤 나머지를 채운다."""
    ranked = sorted(pool, key=lambda q: (hash_seed(f"{nonce}|{q.id}"), q.id))
    picked: list[Question] = []
    used_types: set[str] = set()
    for q in ranked:
        if len(picked) >= count:
            break
        if q.question_type not in used_types:
            used_types.add(q.question_type)
            picked.append(q)
    for q in ranked:
        if len(picked) >= count:
            break
        if q not in picked:
            picked.append(q)
    return sorted(picked, key=lambda q: hash_seed(f"order|{nonce}|{q.id}"))


def shuffled_options(question: Question, nonce: str) -> list[str]:
    return [question.options[i] for i in option_order(nonce, question.id, len(question.options))]


# ---- 채점 ----


@dataclass(frozen=True)
class SubmittedAnswer:
    question_id: str
    selected: int  # 화면에 보인(섞인) 보기 기준. 미응답·모르겠어요는 -1
    time_spent_sec: int = 0
    unsure: bool = False


def _grade(question: Question, selected: int | None, nonce: str) -> dict[str, Any]:
    order = option_order(nonce, question.id, len(question.options))
    correct = order.index(question.correct_answer)
    valid = selected is not None and 0 <= selected < len(question.options)
    chosen = selected if valid and selected is not None else UNANSWERED
    return {
        "question_id": question.id,
        "area": question.area,
        "area_label": AREA_LABELS.get(question.area, question.area),
        "question": question.question,
        "options": [question.options[i] for i in order],
        "selected": chosen,
        "correct_answer": correct,
        "is_correct": chosen != UNANSWERED and chosen == correct,
        "evidence": question.evidence,
        "explanation": question.explanation,
    }


def grade_answers(
    questions: Sequence[Question], answers: Sequence[SubmittedAnswer], nonce: str
) -> list[dict[str, Any]]:
    """지문 문항 채점. 결과는 저장(`answers` JSON)과 응답에 그대로 쓰는 dict다."""
    by_id = {a.question_id: a for a in reversed(answers)}  # 같은 문항이 여러 번이면 첫 답
    graded = []
    for q in questions:
        submitted = by_id.get(q.id)
        result = _grade(q, submitted.selected if submitted else None, nonce)
        result["unsure"] = bool(submitted and submitted.unsure)
        time = submitted.time_spent_sec if submitted else 0
        result["time_spent_sec"] = min(max(time, 0), 3600)
        graded.append(result)
    return graded


def grade_word_question(question: Question, selected: int | None, nonce: str) -> dict[str, Any]:
    """낱말 문항 하나의 채점(섞인 보기 기준). 즉시 확인과 최종 채점이 같은 함수를 쓴다."""
    result = _grade(question, selected, nonce)
    result["area"] = "vocabulary"
    result["area_label"] = AREA_LABELS["vocabulary"]
    result["evidence"] = ""
    result |= {"unsure": False, "time_spent_sec": 0, "question_type": question.question_type}
    return result


def compute_area_scores(graded: Sequence[dict[str, Any]]) -> dict[str, int | None]:
    """영역 점수 = 정답 비율(0~100). 하한·시간 가산점 없음. 그 영역 문항이 없으면 None."""
    scores: dict[str, int | None] = {}
    for area in QUESTION_AREAS:
        items = [g for g in graded if g["area"] == area]
        correct = sum(1 for g in items if g["is_correct"])
        scores[area] = js_round(100 * correct / len(items)) if items else None
    return scores


@dataclass(frozen=True)
class Fluency:
    raw_wpm: float
    score: int | None  # 권장 속도 대비 %(최대 100). 측정하지 않으면 None
    reason: Literal["ok", "toddler", "too_fast"]


def compute_fluency(word_count: int, seconds: float, grade_level: int) -> Fluency:
    norm = norm_for(grade_level)
    raw_wpm = js_round(word_count / (max(seconds, 1) / 60) * 10) / 10
    if grade_level == 0:
        return Fluency(raw_wpm, None, "toddler")
    if raw_wpm > norm.max_wpm:
        return Fluency(raw_wpm, None, "too_fast")
    return Fluency(raw_wpm, min(100, js_round(raw_wpm / norm.target_wpm * 100)), "ok")


def compute_total(area_scores: dict[str, int | None]) -> int:
    """총점 = 이해 영역 점수의 평균(영역 균등). 속도는 넣지 않는다."""
    values = [v for a in QUESTION_AREAS if (v := area_scores.get(a)) is not None]
    return js_round(sum(values) / len(values)) if values else 0


def tier_for(total: int) -> str:
    if total >= 90:
        return "숲 독서가 Lv.4"
    if total >= 70:
        return "나무 독서가 Lv.3"
    if total >= 45:
        return "새싹 독서가 Lv.2"
    return "씨앗 독서가 Lv.1"


def pick_extremes(area_scores: dict[str, int | None]) -> tuple[str, str]:
    """(가장 낮은 영역, 가장 높은 영역). 모두 같거나 없으면 둘 다 balanced."""
    entries = [(a, v) for a in QUESTION_AREAS if (v := area_scores.get(a)) is not None]
    if not entries:
        return "balanced", "balanced"
    low = min(v for _, v in entries)
    high = max(v for _, v in entries)
    if low == high:
        return "balanced", "balanced"
    weakest = next(a for a, v in entries if v == low)
    strength = next(a for a, v in entries if v == high)
    return weakest, strength
