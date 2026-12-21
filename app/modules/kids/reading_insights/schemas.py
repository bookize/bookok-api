"""자녀 독서 성향 분석·4주 독서 플랜 API 스키마(.../reading-analysis, .../reading-plan).

키즈 Edge `chat`(expert 모드의 분석·코치 프롬프트)과 `reading-plan`의 결과 모양을 따른다. 결과는
저장하지 않는다. 점수는 AI가 독서 기록으로 추정한 참고 수치다.
"""

from typing import Annotated, Literal

from pydantic import BeforeValidator, Field

from app.core.schema import CamelModel

ANALYSIS_SUBJECTS = ("어휘력", "이해력", "상상력", "탐구심", "독서습관")
CATEGORIES = (
    "그림책",
    "과학/자연",
    "역사/인물",
    "철학 · 인성",
    "예술/음악",
    "수학 · 논리",
    "창작 · 문학",
)
Category = Literal[
    "그림책", "과학/자연", "역사/인물", "철학 · 인성", "예술/음악", "수학 · 논리", "창작 · 문학"
]


def _strip(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


Short = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=30)]


class KidsAnalysisScore(CamelModel):
    subject: Literal["어휘력", "이해력", "상상력", "탐구심", "독서습관"]
    score: int = Field(ge=0, le=100)


class KidsReadingAnalysis(CamelModel):
    summary: str = Field(description="부모용 분석 리포트(마크다운)")
    scores: list[KidsAnalysisScore] = Field(
        description="영역별 참고 점수(AI 추정, 공식 진단 아님). 순서는 어휘력·이해력·상상력·탐구심·"
        "독서습관"
    )
    keywords: list[str] = Field(description="다음 독서를 넓힐 키워드(최대 5개)")
    recommended_category: Category = Field(description="넓혀 볼 분야 하나(AI 코치 한마디)")
    coaching_message: str = Field(description="부모님께 드리는 코칭 한 문장")
    based_on_books: int = Field(description="분석에 쓴 최근 독서 기록 수(최대 5)")


class KidsPlanRequest(CamelModel):
    keywords: list[Short] = Field(
        default_factory=list, max_length=10, description="분석 키워드(최대 10개, 각 1~30자)"
    )
    missing_genres: list[Short] = Field(
        default_factory=list, max_length=10, description="부족한 장르(최대 10개, 각 1~30자)"
    )


class KidsPlanBookSuggestion(CamelModel):
    """책 유형 제안. 실제 책 제목이 아니다."""

    genre: str
    suggestion: str
    reason: str


class KidsWeeklyPlan(CamelModel):
    week: int = Field(ge=1, le=4)
    theme: str
    goals: list[str]
    recommended_books: list[KidsPlanBookSuggestion]
    activities: list[str]


class KidsReadingPlan(CamelModel):
    summary: str
    monthly_goal: int = Field(ge=1, le=60, description="4주 목표 권수")
    weekly_plans: list[KidsWeeklyPlan] = Field(description="4주 계획. AI가 실패한 모양이면 빈 목록")
    tips: list[str]
    strength_areas: list[str]
    improvement_areas: list[str]
