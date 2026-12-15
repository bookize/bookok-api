"""성인 연간 독서 목표 계약(/api/v1/reading-goals, 이슈 #73).

API 스키마는 CamelModel. 연도·권수의 범위는 DB의 CHECK(`app/modules/bookok/models.py`의
`ReadingGoal`, 마이그레이션 `0007`)와 같고, 이 값들이 어긋나지 않는지는 `tests/postgres`가 본다.
"""

from typing import Annotated

from pydantic import Field

from app.core.schema import CamelModel

YEAR_MIN = 1900
YEAR_MAX = 2100
TARGET_MIN = 1
TARGET_MAX = 1000

# 문자열 "12"나 true, 12.5는 받지 않는다(정수만). JSON 숫자 12는 정수로 들어온다
TargetCount = Annotated[
    int,
    Field(
        strict=True,
        ge=TARGET_MIN,
        le=TARGET_MAX,
        description=f"그 해 목표 권수({TARGET_MIN}~{TARGET_MAX})",
        examples=[12],
    ),
]


class SetGoalRequest(CamelModel):
    target_count: TargetCount


class GoalItem(CamelModel):
    year: int = Field(description=f"목표 연도({YEAR_MIN}~{YEAR_MAX})")
    target_count: int
    read_count: int = Field(
        description=(
            "그 해에 읽은 기록 건수(읽은 날짜 기준, `GET /api/v1/reading-records/stats`의 "
            "`totalCount`와 같은 기준). 진행률은 앱이 `readCount / targetCount`로 계산한다"
            "(목표를 넘으면 1을 넘는다)"
        )
    )


class GoalListResponse(CamelModel):
    items: list[GoalItem] = Field(description="연도 내림차순. 목표가 없으면 빈 목록")
