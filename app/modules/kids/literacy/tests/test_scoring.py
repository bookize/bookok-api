"""채점 규칙(키즈 `scripts/tests/literacy-scoring.test.mjs` 사례 이전 + JS 원본과 같은 수 확인)."""

import pytest

from app.modules.kids.literacy import scoring
from app.modules.kids.literacy.scoring import Question, SubmittedAnswer


def make_questions() -> list[Question]:
    return [
        Question(id=f"q-{area}", area=area, question=f"{area}?", options=["a", "b", "c", "d"],
                 correct_answer=1, explanation="x", evidence="e")
        for area in scoring.QUESTION_AREAS
    ]  # fmt: skip


def answers_for(questions, nonce, pick_correct) -> list[SubmittedAnswer]:
    result = []
    for q in questions:
        correct = scoring.option_order(nonce, q.id, 4).index(q.correct_answer)
        selected = correct if pick_correct(q) else (correct + 1) % 4
        result.append(SubmittedAnswer(q.id, selected, 10))
    return result


@pytest.mark.parametrize(
    ("nonce", "question_id", "expected"),
    [
        ("n1", "q1", [0, 2, 1, 3]),
        ("a6c1f0de-1111-4a2b-9c3d-000000000001", "b7d2e1ef-2222-4b3c-8d4e-000000000002",
         [2, 0, 3, 1]),
        ("", "", [3, 0, 1, 2]),
        ("가나다", "q", [3, 1, 2, 0]),
    ],
)  # fmt: skip
def test_option_order_matches_js_original(nonce, question_id, expected):
    assert scoring.option_order(nonce, question_id, 4) == expected


def test_hash_seed_matches_js_original():
    cases = {"": 2166136261, "a": 3826002220, "n1|q1": 2575598826, "한글": 3076352705}
    assert {s: scoring.hash_seed(s) for s in cases} == cases


def test_option_order_is_permutation_and_unbiased():
    assert sorted(scoring.option_order("n1", "q1", 4)) == [0, 1, 2, 3]
    counts = [0, 0, 0, 0]
    for i in range(2000):
        counts[scoring.option_order(f"n{i}", "q", 4).index(1)] += 1
    assert all(400 < c < 600 for c in counts), counts


def test_all_correct_is_100_and_balanced():
    qs = make_questions()
    graded = scoring.grade_answers(qs, answers_for(qs, "n", lambda _: True), "n")
    scores = scoring.compute_area_scores(graded)
    assert set(scores.values()) == {100}
    assert scoring.compute_total(scores) == 100
    assert scoring.pick_extremes(scores) == ("balanced", "balanced")
    assert scoring.tier_for(100) == "숲 독서가 Lv.4"


def test_all_wrong_is_zero_without_floor():
    qs = make_questions()
    graded = scoring.grade_answers(qs, answers_for(qs, "n", lambda _: False), "n")
    assert scoring.compute_total(scoring.compute_area_scores(graded)) == 0


def test_unanswered_and_out_of_range_are_wrong():
    qs = make_questions()
    answers = [SubmittedAnswer(qs[0].id, -1), SubmittedAnswer(qs[1].id, 4, 99999)]
    graded = scoring.grade_answers(qs, answers, "n")
    assert [g["selected"] for g in graded] == [-1, -1, -1, -1]
    assert not any(g["is_correct"] for g in graded)
    assert graded[1]["time_spent_sec"] == 3600


def test_first_answer_wins_for_duplicates():
    q = make_questions()[0]
    correct = scoring.option_order("n", q.id, 4).index(1)
    answers = [SubmittedAnswer(q.id, correct), SubmittedAnswer(q.id, (correct + 1) % 4)]
    assert scoring.grade_answers([q], answers, "n")[0]["is_correct"] is True


def test_area_ratio_and_extremes():
    qs = [
        *make_questions(),
        Question(id="q-factual-2", area="factual", question="?", options=["a", "b", "c", "d"],
                 correct_answer=1, explanation="x", item_order=1),
    ]  # fmt: skip
    graded = scoring.grade_answers(qs, answers_for(qs, "n", lambda q: q.id != "q-factual-2"), "n")
    scores = scoring.compute_area_scores(graded)
    assert scores["factual"] == 50
    assert scoring.compute_total(scores) == 88  # (100+50+100+100)/4 = 87.5 → 88(JS 반올림)
    assert scoring.pick_extremes(scores) == ("factual", "vocabulary")


def test_fluency():
    assert scoring.compute_fluency(100, 60, 0).reason == "toddler"
    too_fast = scoring.compute_fluency(1000, 60, 2)
    assert (too_fast.score, too_fast.reason) == (None, "too_fast")
    ok = scoring.compute_fluency(135, 60, 2)
    assert (ok.raw_wpm, ok.score, ok.reason) == (135.0, 100, "ok")
    assert scoring.compute_fluency(100, 60, 2).score == 74


def word(i: int, qtype: str) -> Question:
    return Question(id=f"w{i}", area="vocabulary", question="?", options=["a", "b", "c", "d"],
                    correct_answer=0, explanation="x", question_type=qtype)  # fmt: skip


def test_pick_word_questions_is_deterministic_and_diverse():
    pool = [word(i, t) for i, t in enumerate(scoring.WORD_QUESTION_TYPES * 3)]
    picked = scoring.pick_word_questions(pool, "n")
    assert picked == scoring.pick_word_questions(list(reversed(pool)), "n")
    assert len({q.question_type for q in picked}) == 6
    assert picked != scoring.pick_word_questions(pool, "other")
    assert len(scoring.pick_word_questions(pool[:4], "n")) == 4


def test_word_grading_and_word_mode_replaces_vocabulary():
    w = word(1, "cloze")
    correct = scoring.option_order("n", w.id, 4).index(0)
    assert scoring.grade_word_question(w, correct, "n")["is_correct"] is True
    unanswered = scoring.grade_word_question(w, None, "n")
    assert (unanswered["selected"], unanswered["is_correct"]) == (-1, False)
    served = scoring.served_passage_questions(make_questions(), word_mode=True)
    assert "vocabulary" not in {q.area for q in served}
    assert scoring.covers_all_areas(served, word_mode=True)
    assert not scoring.covers_all_areas(served, word_mode=False)


def test_at_most_three_per_area_by_item_order():
    qs = [Question(id=f"f{i}", area="factual", question="?", options=["a"] * 4, correct_answer=0,
                   explanation="", item_order=5 - i) for i in range(5)]  # fmt: skip
    assert [q.id for q in scoring.select_served_questions(qs)] == ["f4", "f3", "f2"]
