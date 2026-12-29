"""문해력 진단 API 스키마(/api/v1/kids/children/{child_id}/literacy/*).

정답·근거·해설은 채점(제출)과 낱말 문항 확인 응답에서만 내린다. 보기는 세션마다 섞인 순서이고,
`selected`·`correctAnswer`도 그 섞인 순서 기준 번호(0~3, 미응답·모르겠어요는 -1)다.
"""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.core.schema import CamelModel

LIST_DEFAULT_LIMIT = 10
LIST_MAX_LIMIT = 30  # 진단마다 처방 도서(최대 3권)를 예스24로 채운다

Token = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class StartSessionRequest(CamelModel):
    grade_level: int = Field(ge=0, le=6, description="0 유아, 1~6 초등 학년")


class Passage(CamelModel):
    id: UUID
    title: str
    content: str
    grade_level: int
    grade_label: str = Field(examples=["초등 2학년"])
    genre: str
    interest_tags: list[str]
    word_count: int = Field(description="어절 수")
    char_count: int
    source_attribution: str | None
    key_vocabularies: Any = Field(description="핵심 어휘(지문 제작 때 정한 JSON 그대로)")
    norm_wpm: int = Field(description="학년별 참고 읽기 속도(어절/분)")


class SessionQuestion(CamelModel):
    id: UUID
    area: str = Field(description="vocabulary·factual·inferential·critical")
    question: str
    options: list[str] = Field(description="섞인 순서의 보기 4개")


class SessionWordQuestion(SessionQuestion):
    question_type: str = Field(description="cloze·synonym·antonym·meaning·spelling·odd_one_out")


class StartSessionResponse(CamelModel):
    session_token: str = Field(description="확인·제출에 그대로 보낸다. 2시간 유효")
    passage: Passage
    questions: list[SessionQuestion] = Field(description="지문 문항")
    word_questions: list[SessionWordQuestion] = Field(
        description="지문 없이 푸는 낱말 퀴즈. 낱말 문항이 모자란 학년은 빈 목록"
        "(지문 어휘 문항을 낸다)"
    )


class CheckWordRequest(CamelModel):
    session_token: Token
    question_id: UUID
    selected: int = Field(ge=0, le=3, description="섞인 보기 기준 번호")


class CheckWordResponse(CamelModel):
    question_id: UUID
    selected: int = Field(description="서버가 고정한 첫 답(다시 보내도 바뀌지 않는다)")
    is_correct: bool
    correct_answer: int
    """섞인 보기 기준 번호"""
    explanation: str


class SubmitAnswer(CamelModel):
    question_id: UUID
    selected: int = Field(ge=-1, le=3, description="섞인 보기 기준 번호. 미응답·모르겠어요는 -1")
    time_spent_sec: int = Field(0, ge=0, le=3600)
    unsure: bool = Field(False, description="'잘 모르겠어요'를 직접 골랐다")


class SubmitRequest(CamelModel):
    session_token: Token
    reading_time_seconds: float = Field(
        ge=0, le=7200, description="지문을 읽은 시간. 서버가 확인한 경과 시간을 넘으면 줄인다"
    )
    answers: list[SubmitAnswer] = Field(
        max_length=40, description="지문 문항 답. 낱말 문항은 확인 때 고정한 답으로 채점한다"
    )


class GradedAnswer(CamelModel):
    """채점한 문항. 옛 진단(이관)도 같은 모양으로 읽는다."""

    question_id: str
    area: str
    area_label: str = ""
    question: str = ""
    options: list[str] = Field(default_factory=list)
    selected: int = -1
    correct_answer: int = 0
    is_correct: bool = False
    unsure: bool = False
    evidence: str = ""
    explanation: str = ""
    time_spent_sec: int = 0
    question_type: str | None = Field(None, description="낱말 문항이면 유형, 지문 문항은 null")


class PrescribedBook(CamelModel):
    """처방 도서. 책 정보는 예스24에서 채운다(DB에는 ISBN만). 조회하지 못하면 제목 등이 null."""

    isbn13: str
    title: str | None
    author: str | None
    publisher: str | None
    cover_url: str | None
    rating: float | None
    buy_url: str | None
    prescription_area: str = Field(description="처방 영역 이름", examples=["추론적 이해"])
    prescription_reason: str


class Assessment(CamelModel):
    id: UUID
    scoring_version: int
    passage_id: UUID
    passage_title: str
    passage_content: str
    passage_genre: str
    word_count: int
    grade_level: int
    grade_label: str
    norm_wpm: int
    reading_time_seconds: int
    raw_wpm: float
    """읽기 속도(어절/분)"""
    effective_wpm: float
    """학년별 최대 속도로 자른 읽기 속도"""
    fluency_reason: Literal["ok", "toddler", "too_fast"]
    """읽기 속도 점수를 낸 결과. toddler: 유아라 내지 않음, too_fast: 너무 빨라 내지 않음"""
    score_vocabulary: int
    score_factual: int
    score_inferential: int
    score_critical: int
    score_fluency: int | None = Field(description="유아이거나 너무 빠르면 null")
    total_bli_score: int
    """어휘·사실·추론·비판 네 영역 점수의 평균(0~100). 읽기 속도는 넣지 않는다"""
    bli_tier: str = Field(examples=["새싹 독서가 Lv.2"])
    weakest_area: str = Field(description="영역 코드. 차이가 없으면 balanced")
    weakest_area_label: str
    strength_area: str
    strength_area_label: str
    ai_diagnosis_summary: str = Field(description="부모용 총평(마크다운). AI가 실패하면 템플릿")
    coaching_tip: str
    answers: list[GradedAnswer]
    prescribed_keywords: list[str]
    prescribed_books: list[PrescribedBook]
    created_at: datetime


class ListAssessmentsQuery(CamelModel):
    limit: int = Field(LIST_DEFAULT_LIMIT, ge=1, le=LIST_MAX_LIMIT)
    cursor: str | None = None


class AssessmentListResponse(CamelModel):
    items: list[Assessment]
    next_cursor: str | None
