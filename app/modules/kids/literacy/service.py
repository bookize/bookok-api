"""문해력 진단: 출제(세션 시작) → 낱말 문항 확인 → 채점·저장, 진단 이력.

키즈 Edge `literacy-test`(start·check·submit)를 옮겼다. 달라진 점:
- 로그인한 부모의 내 자녀만 진단한다(게스트·자녀 없는 진단 없음). 관심사는 DB의 자녀 값을 쓴다
- 처방 도서는 ISBN만 저장하고 응답할 때 예스24로 채운다. 키즈 분류 도서만 고른다
- 한 번만 제출하는 검사는 `session_nonce` 유니크 인덱스가 한다
- 외부 호출(예스24·AI) 동안 DB 연결을 붙잡지 않는다
자녀 이름·점수·총평·답은 로그에 남기지 않는다.
"""

import asyncio
import random
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.display import UNKNOWN_AUTHOR, clean_author, display_title, to_rating
from app.modules.kids import books, store
from app.modules.kids.cursor import decode_cursor, encode_cursor
from app.modules.kids.kst import as_utc
from app.modules.kids.models import LiteracyAssessment, LiteracyPassage

from . import prescriptions, repository, scoring, session, summary
from .schemas import (
    Assessment,
    CheckWordRequest,
    CheckWordResponse,
    GradedAnswer,
    ListAssessmentsQuery,
    Passage,
    PrescribedBook,
    SessionQuestion,
    SessionWordQuestion,
    StartSessionResponse,
    SubmitRequest,
)

DEFAULT_CHILD_NAME = "우리 아이"
MIN_READING_SECONDS = 5
DEFAULT_READING_SECONDS = 30
FluencyReason = Literal["ok", "toddler", "too_fast"]
_NAME_STRIP = re.compile(r"[\x00-\x1f\x7f<>&\"'`\[\]()*_#|\\]")


class ChildNotFound(Exception):
    """자녀가 없거나 내 자녀가 아니다. 404 not_found."""


class PassageNotFound(Exception):
    """이 학년에 낼 지문이 없거나, 제출한 세션의 지문을 더 쓸 수 없다. 404 passage_not_found."""


class QuestionsNotReady(Exception):
    """지문 문항이 영역을 다 갖추지 못했다. 503 questions_not_ready."""


class QuestionNotInSession(Exception):
    """이 세션에서 낸 낱말 문항이 아니다. 400 invalid_session."""


def _child_name(child: repository.ChildInfo) -> str:
    """화면·총평에 들어가므로 마크업·제어 문자를 지우고 20자로 줄인다(Edge와 같다)."""
    raw = child.nickname or child.name or ""
    return _NAME_STRIP.sub("", raw).strip()[:20] or DEFAULT_CHILD_NAME


async def _child(user_id: UUID, child_id: int) -> repository.ChildInfo:
    async with store.transaction(user_id) as db:
        child = await repository.get_child(db, user_id, child_id)
    if child is None:
        raise ChildNotFound
    return child


def _pick_passage(
    candidates: list[LiteracyPassage], recent: set[UUID], topics: list[str]
) -> LiteracyPassage | None:
    """최근 10회에 안 푼 지문 우선, 관심사 태그가 많이 겹칠수록 우선(약간의 무작위)."""
    if not candidates:
        return None
    unvisited = [p for p in candidates if p.id not in recent]
    pool = unvisited or candidates

    def score(p: LiteracyPassage) -> float:
        tags = p.interest_tags or []
        return sum(1 for t in topics if t in tags) + random.random() * 0.5  # noqa: S311

    return max(pool, key=score)


def _passage(p: LiteracyPassage) -> Passage:
    norm = scoring.norm_for(p.grade_level)
    return Passage(
        id=p.id,
        title=p.title,
        content=p.content,
        grade_level=p.grade_level,
        grade_label=norm.label,
        genre=p.genre,
        interest_tags=list(p.interest_tags or []),
        word_count=p.word_count,
        char_count=p.char_count,
        source_attribution=p.source_attribution,
        key_vocabularies=p.key_vocabularies or [],
        norm_wpm=norm.target_wpm,
    )


async def start(user_id: UUID, child_id: int, grade_level: int) -> StartSessionResponse:
    async with store.transaction(user_id) as db:
        child = await repository.get_child(db, user_id, child_id)
        if child is None:
            raise ChildNotFound
        recent = await repository.recent_passage_ids(db, user_id, child_id)
        passage = _pick_passage(
            await repository.active_passages(db, grade_level), recent, child.preferred_topics
        )
        if passage is None:
            raise PassageNotFound
        questions = await repository.passage_questions(db, passage.id)
        pool = await repository.word_pool(db, passage.grade_level)
    word_mode = len(pool) >= scoring.MIN_WORD_POOL
    # 영역이 빠진 채로 시작하면 측정하지 않은 영역이 점수처럼 보인다
    if not scoring.covers_all_areas(questions, word_mode):
        raise QuestionsNotReady
    nonce = uuid4()
    served = scoring.served_passage_questions(questions, word_mode)
    words = scoring.pick_word_questions(pool, str(nonce)) if word_mode else []
    token = session.issue(user_id, child_id, passage.id, nonce, [UUID(q.id) for q in words])
    return StartSessionResponse(
        session_token=token,
        passage=_passage(passage),
        questions=[
            SessionQuestion(
                id=UUID(q.id),
                area=q.area,
                question=q.question,
                options=scoring.shuffled_options(q, str(nonce)),
            )
            for q in served
        ],
        word_questions=[
            SessionWordQuestion(
                id=UUID(q.id),
                area=q.area,
                question_type=q.question_type,
                question=q.question,
                options=scoring.shuffled_options(q, str(nonce)),
            )
            for q in words
        ],
    )


async def check_word(user_id: UUID, child_id: int, req: CheckWordRequest) -> CheckWordResponse:
    """첫 답만 인정한다. 같은 문항을 다시 보내면 처음 답으로 다시 알려 준다."""
    sess = session.verify(req.session_token, user_id, child_id)
    if req.question_id not in sess.word_ids:
        raise QuestionNotInSession
    async with store.transaction(user_id) as db:
        if not await store.owns_child(db, user_id, child_id):
            raise ChildNotFound
        question = (await repository.word_questions(db, [req.question_id])).get(
            str(req.question_id)
        )
        if question is None:
            raise QuestionNotInSession  # 세션 뒤에 문항이 지워졌다
        selected = await repository.lock_word_answer(db, sess.nonce, req.question_id, req.selected)
    graded = scoring.grade_word_question(question, selected, str(sess.nonce))
    return CheckWordResponse(
        question_id=req.question_id,
        selected=graded["selected"],
        is_correct=graded["is_correct"],
        correct_answer=graded["correct_answer"],
        explanation=graded["explanation"],
    )


@dataclass(frozen=True)
class _Loaded:
    child: repository.ChildInfo
    passage: LiteracyPassage
    questions: list[scoring.Question]
    words: dict[str, scoring.Question]
    locked: dict[str, int]
    read_isbns: set[str]


async def _load_for_submit(user_id: UUID, child_id: int, sess: session.Session) -> _Loaded:
    async with store.transaction(user_id) as db:
        child = await repository.get_child(db, user_id, child_id)
        if child is None:
            raise ChildNotFound
        if await repository.is_submitted(db, sess.nonce):
            raise repository.AlreadySubmitted
        passage = await repository.get_passage(db, sess.passage_id)
        if passage is None:
            raise PassageNotFound
        return _Loaded(
            child=child,
            passage=passage,
            questions=await repository.passage_questions(db, passage.id),
            words=await repository.word_questions(db, list(sess.word_ids)),
            locked=await repository.locked_word_answers(db, sess.nonce),
            read_isbns=await repository.read_isbns(db, user_id, child_id),
        )


async def submit(user_id: UUID, child_id: int, req: SubmitRequest) -> Assessment:
    sess = session.verify(req.session_token, user_id, child_id)
    data = await _load_for_submit(user_id, child_id, sess)
    passage = data.passage
    word_mode = bool(sess.word_ids)
    if not scoring.covers_all_areas(data.questions, word_mode):
        raise PassageNotFound
    nonce = str(sess.nonce)

    # 1. 채점. 낱말 문항은 보낸 답이 아니라 확인 때 고정한 첫 답으로 채점한다(못 푼 문항은 오답)
    graded_passage = scoring.grade_answers(
        scoring.served_passage_questions(data.questions, word_mode),
        [
            scoring.SubmittedAnswer(str(a.question_id), a.selected, a.time_spent_sec, a.unsure)
            for a in req.answers
        ],
        nonce,
    )
    graded_words = [
        scoring.grade_word_question(data.words[str(wid)], data.locked.get(str(wid)), nonce)
        for wid in sess.word_ids
        if str(wid) in data.words
    ]
    graded = graded_words + graded_passage
    area_scores = scoring.compute_area_scores(graded)
    total_score = scoring.compute_total(area_scores)
    weakest, strength = scoring.pick_extremes(area_scores)
    correct = sum(1 for g in graded if g["is_correct"])

    # 2. 읽기 속도(참고). 보낸 시간은 서버가 확인한 경과 시간을 넘을 수 없다
    reported = req.reading_time_seconds or DEFAULT_READING_SECONDS
    seconds = round(
        min(
            max(reported, MIN_READING_SECONDS),
            max(sess.elapsed_seconds, MIN_READING_SECONDS),
        )
    )
    fluency = scoring.compute_fluency(passage.word_count, seconds, passage.grade_level)
    effective_wpm = min(fluency.raw_wpm, scoring.norm_for(passage.grade_level).max_wpm)

    # 3. 보완 도서와 AI 총평(서로 독립이라 함께, DB 연결 없이)
    child_name = _child_name(data.child)
    keywords = prescriptions.keywords_for(weakest, passage.grade_level)
    isbns, ai_text = await asyncio.gather(
        prescriptions.find_books(keywords, data.read_isbns),
        summary.ai_summary(
            child_name,
            passage.grade_level,
            passage.title,
            passage.genre,
            passage.word_count,
            len(graded),
            correct,
            area_scores,
            weakest,
            strength,
        ),
    )
    diagnosis = ai_text or summary.template(
        child_name,
        passage.grade_level,
        passage.title,
        word_mode,
        len(graded),
        correct,
        weakest,
        strength,
    )

    # 4. 저장(진단 + 익명 문항 통계)
    assessment_id = uuid4()
    now = datetime.now(UTC)
    values: dict[str, Any] = {
        "id": assessment_id,
        "user_id": user_id,
        "child_id": child_id,
        "passage_id": passage.id,
        "grade_level": passage.grade_level,
        "reading_time_seconds": seconds,
        "raw_wpm": fluency.raw_wpm,
        "effective_wpm": effective_wpm,
        "answers": graded,
        "score_vocabulary": area_scores["vocabulary"] or 0,
        "score_factual": area_scores["factual"] or 0,
        "score_inferential": area_scores["inferential"] or 0,
        "score_critical": area_scores["critical"] or 0,
        "score_fluency": fluency.score,
        "total_bli_score": total_score,
        "bli_tier": scoring.tier_for(total_score),
        "weakest_area": weakest,
        "strength_area": strength,
        "ai_diagnosis_summary": diagnosis,
        "prescribed_keywords": keywords,
        "prescribed_isbns": isbns,
        "scoring_version": scoring.SCORING_VERSION,
        "passage_snapshot": {
            "title": passage.title,
            "content": passage.content,
            "genre": passage.genre,
            "word_count": passage.word_count,
        },
        "session_nonce": sess.nonce,
        "created_at": now,
    }
    item_logs = [
        {
            "session_nonce": sess.nonce,
            "assessment_id": assessment_id,
            "question_id": UUID(g["question_id"]),
            "passage_id": None if g.get("question_type") else passage.id,
            "grade_level": passage.grade_level,
            "area": g["area"],
            "question_type": g.get("question_type") or "passage",
            "selected": g["selected"],
            "correct_answer": g["correct_answer"],
            "is_correct": g["is_correct"],
            "unsure": g["unsure"],
            "time_spent_sec": g["time_spent_sec"],
            "total_score": total_score,
        }
        for g in graded
    ]
    async with store.transaction(user_id) as db:
        if not await store.owns_child(db, user_id, child_id):
            raise ChildNotFound  # 외부 호출 사이에 자녀가 지워졌다
        await repository.add_assessment(db, values, item_logs)
        row = await db.get(LiteracyAssessment, assessment_id)
    if row is None:
        raise RuntimeError("방금 저장한 진단을 읽지 못했다")
    return (await _to_items([row], {passage.id: passage}, child_name))[0]


# ---- 이력 ----


@dataclass(frozen=True)
class AssessmentPage:
    items: list[Assessment]
    next_cursor: str | None


async def list_page(user_id: UUID, child_id: int, query: ListAssessmentsQuery) -> AssessmentPage:
    """최신순. 잘못된 커서는 InvalidCursor(라우터가 400으로 바꾼다)."""
    after = decode_cursor(query.cursor) if query.cursor is not None else None
    async with store.transaction(user_id) as db:
        child = await repository.get_child(db, user_id, child_id)
        if child is None:
            raise ChildNotFound
        rows, has_more = await repository.list_assessments(
            db, user_id, child_id, limit=query.limit, after=after
        )
        # 지문 스냅샷이 없는 옛 진단만 지문 테이블에서 채운다
        missing = {r.passage_id for r in rows if not isinstance(r.passage_snapshot, dict)}
        passages = await repository.passages_by_id(db, missing)
    last = rows[-1] if rows else None
    next_cursor = (
        encode_cursor(as_utc(last.created_at), last.id)
        if has_more and last and last.created_at
        else None
    )
    items = await _to_items(rows, passages, _child_name(child))
    return AssessmentPage(items=items, next_cursor=next_cursor)


def _answers(raw: Any) -> list[GradedAnswer]:
    if not isinstance(raw, list):
        return []
    answers = []
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("question_id"), str):
            answers.append(GradedAnswer.model_validate(item))
    return answers


def _prescribed_book(isbn: str, yes24: Yes24Book | None, area: str, reason: str) -> PrescribedBook:
    author = clean_author(yes24.author) if yes24 else None
    return PrescribedBook(
        isbn13=isbn,
        title=display_title(yes24.title) if yes24 else None,
        author=None if author in (None, UNKNOWN_AUTHOR) else author,
        publisher=(yes24.publisher or None) if yes24 else None,
        cover_url=(yes24.cover or None) if yes24 else None,
        rating=to_rating(yes24.star_score) if yes24 else None,
        buy_url=(yes24.link or None) if yes24 else None,
        prescription_area=prescriptions.area_label(area),
        prescription_reason=reason,
    )


def _fluency_reason(grade_level: int, score: int | None) -> FluencyReason:
    if grade_level == 0:
        return "toddler"
    return "ok" if score is not None else "too_fast"


async def _to_items(
    rows: list[LiteracyAssessment], passages: dict[UUID, LiteracyPassage], child_name: str
) -> list[Assessment]:
    found = await books.lookup_books([i for r in rows for i in (r.prescribed_isbns or [])])
    items = []
    for r in rows:
        snap = r.passage_snapshot if isinstance(r.passage_snapshot, dict) else {}
        joined = passages.get(r.passage_id)
        norm = scoring.norm_for(r.grade_level)
        prescription = prescriptions.prescription_for(r.weakest_area)
        reason = prescriptions.reason_for(r.weakest_area, child_name, r.grade_level)
        prescribed = [
            _prescribed_book(isbn, found.get(isbn), r.weakest_area, reason)
            for isbn in r.prescribed_isbns or []
        ]
        items.append(
            Assessment(
                id=r.id,
                scoring_version=r.scoring_version,
                passage_id=r.passage_id,
                passage_title=str(snap.get("title") or (joined.title if joined else "")),
                passage_content=str(snap.get("content") or (joined.content if joined else "")),
                passage_genre=str(snap.get("genre") or (joined.genre if joined else "")),
                word_count=int(snap.get("word_count") or (joined.word_count if joined else 0)),
                grade_level=r.grade_level,
                grade_label=norm.label,
                norm_wpm=norm.target_wpm,
                reading_time_seconds=r.reading_time_seconds,
                raw_wpm=float(r.raw_wpm),
                effective_wpm=float(r.effective_wpm),
                fluency_reason=_fluency_reason(r.grade_level, r.score_fluency),
                score_vocabulary=r.score_vocabulary,
                score_factual=r.score_factual,
                score_inferential=r.score_inferential,
                score_critical=r.score_critical,
                score_fluency=r.score_fluency,
                total_bli_score=r.total_bli_score,
                bli_tier=r.bli_tier,
                weakest_area=r.weakest_area,
                weakest_area_label=prescriptions.area_label(r.weakest_area),
                strength_area=r.strength_area,
                strength_area_label=prescriptions.area_label(r.strength_area),
                ai_diagnosis_summary=r.ai_diagnosis_summary,
                coaching_tip=prescription.coaching_tip,
                answers=_answers(r.answers),
                prescribed_keywords=list(r.prescribed_keywords or []),
                prescribed_books=prescribed,
                created_at=as_utc(r.created_at) if r.created_at else datetime.now(UTC),
            )
        )
    return items
