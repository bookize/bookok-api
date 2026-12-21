"""자녀 맞춤 추천 도서 API 스키마(/api/v1/kids/children/{child_id}/recommendations).

키즈 Edge `recommendations`의 InterestPicks(관심사가 있을 때)와 홈 맞춤 추천 검색(관심사가
없을 때)을 대신한다. 예스24 데이터는 저장하지 않고 응답으로만 내린다.
"""

from typing import Literal

from pydantic import Field

from app.core.schema import CamelModel
from app.modules.kids.book_summary import KidsBookSummary

RecommendationSort = Literal["popular", "latest"]


class KidsRecommendationGroup(CamelModel):
    interest_id: str | None = Field(
        description="관심사 id(insect·animal·friendship·family·emotion·adventure·science·school·"
        "career). 연령 기준 추천이면 null"
    )
    label: str = Field(description="관심사 이름 또는 연령 구간(유아·초등 저학년·초등 고학년)")
    books: list[KidsBookSummary] = Field(description="최대 8권. 다른 묶음과 겹치는 책은 없다")


class KidsRecommendationResponse(CamelModel):
    basis: Literal["interests", "age"] = Field(
        description="`interests` 자녀 관심사(최대 3개) 기준, `age` 관심사가 없어 연령 기준"
    )
    groups: list[KidsRecommendationGroup] = Field(
        description="관심사 기준이면 관심사마다 한 묶음(저장한 순서), 연령 기준이면 한 묶음"
    )
