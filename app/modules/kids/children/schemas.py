"""키즈 자녀 API 스키마(/api/v1/kids/children). 자녀 정보는 아동 개인정보라 로그에 남기지 않는다."""

from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, BeforeValidator, Field, StringConstraints, model_validator

from app.core.dates import today_kst
from app.core.schema import CamelModel

# 부모 한 명이 둘 수 있는 자녀 수(#50 결정 2026-12-15). 옛 앱에는 한도가 없었다
MAX_CHILDREN = 10
MAX_TOPICS = 3  # 키즈 앱의 MAX_INTERESTS

ChildText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
Topic = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
ConsentVersion = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)
]
# 키즈 앱의 성별 선택. "선택안함"은 null로 보낸다
Gender = Literal["남아", "여아"]
# 키즈 앱의 `type`. 마이그레이션 0011의 CHECK와 같다
AgeGroup = Literal["영아", "유아", "초등저학년", "초등고학년"]


def _strict_iso_date(value: Any) -> Any:
    """YYYY-MM-DD 문자열만 받는다(pydantic 기본은 타임스탬프 숫자 등도 날짜로 받는다)."""
    if value is None:
        return None
    if not (isinstance(value, str) and len(value) == 10 and value[4] == value[7] == "-"):
        raise ValueError("날짜 형식이 올바르지 않습니다.")
    return value


def _plausible_birthdate(value: date | None) -> date | None:
    if value is not None and (value > today_kst() or value.year < 1900):
        raise ValueError("생년월일이 올바르지 않습니다.")
    return value


Birthdate = Annotated[
    date | None, BeforeValidator(_strict_iso_date), AfterValidator(_plausible_birthdate)
]
Topics = Annotated[list[Topic] | None, Field(max_length=MAX_TOPICS)]


def age_group_for(birthdate: date | None, today: date | None = None) -> AgeGroup | None:
    """생년월일에서 연령 구분을 정한다. 키즈 앱 마이페이지 규칙(연도 차이)과 같다.

    0~4세 영아, 5~7세 유아, 8~10세 초등저학년, 11~13세 초등고학년. 그 밖은 null.
    """
    if birthdate is None:
        return None
    age = (today or today_kst()).year - birthdate.year
    if age < 0:
        return None
    if age <= 4:
        return "영아"
    if age <= 7:
        return "유아"
    if age <= 10:
        return "초등저학년"
    if age <= 13:
        return "초등고학년"
    return None


class ChildResponse(CamelModel):
    id: int
    name: str | None
    nickname: str | None
    birthdate: date | None
    gender: str | None
    preferred_topics: list[str] | None
    age_group: AgeGroup | None
    """저장된 값(부모가 고른 값)이 있으면 그 값, 없으면 생년월일로 계산한 값"""


class CreateChildRequest(CamelModel):
    """자녀 추가. 법정대리인(부모)의 동의 버전을 함께 받아 동의 기록 1행을 남긴다."""

    name: ChildText
    birthdate: Birthdate = None
    gender: Gender | None = None
    preferred_topics: Topics = None
    age_group: AgeGroup | None = None
    """부모가 고른 값만 저장한다. 보내지 않으면 저장하지 않고 응답 때마다 생년월일로 계산한다"""
    guardian_consent_version: ConsentVersion


class UpdateChildRequest(CamelModel):
    """보낸 필드만 고친다. 하나 이상 보내야 한다.

    이름·별명은 null로 지울 수 없다. 생년월일·성별·관심 주제·연령 구분은 null로 지운다.
    연령 구분을 null로 지우거나, `ageGroup` 없이 생년월일만 고치면 생년월일로 계산한 값이 나간다.
    생년월일·성별·관심 주제·연령 구분은 Cloud SQL 전환(`KIDS_CLOUDSQL_ENABLED`) 뒤에만 고칠 수 있다.
    """

    name: ChildText | None = None
    nickname: ChildText | None = None
    birthdate: Birthdate = None
    gender: Gender | None = None
    preferred_topics: Topics = None
    age_group: AgeGroup | None = None

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("고칠 필드가 하나 이상 필요하다")
        for field in ("name", "nickname"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field}는 null로 지울 수 없다")
        return self

    def changes(self) -> dict[str, Any]:
        """보낸 필드만(snake_case 컬럼 이름)."""
        return self.model_dump(include=self.model_fields_set)
