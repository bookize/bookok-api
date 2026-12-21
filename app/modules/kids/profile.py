"""키즈 기능이 함께 쓰는 자녀 표시 이름과 나이 계산(문해력 총평, AI 사서 상담, 독서 분석·플랜).

이름은 AI에 보내지 않고 서버가 답에서만 채운다. 화면과 마크다운에 들어가므로 마크업·제어 문자를
지우고 20자로 줄인다(키즈 Edge와 같은 규칙). 이름은 로그에 남기지 않는다.
"""

import re
from datetime import date

DEFAULT_CHILD_NAME = "우리 아이"
PLACEHOLDER = "{아이}"  # AI가 아이를 부르는 자리. 서버가 표시 이름으로 바꾼다

# 생년월일이 없을 때 연령 구분으로 정하는 나이(구간의 가운데쯤)
_AGE_BY_GROUP = {"영아": 3, "유아": 6, "초등저학년": 8, "초등고학년": 11}
_NAME_STRIP = re.compile(r"[\x00-\x1f\x7f<>&\"'`\[\]()*_#|\\]")


def display_name(name: str | None, nickname: str | None) -> str:
    raw = nickname or name or ""
    return _NAME_STRIP.sub("", raw).strip()[:20] or DEFAULT_CHILD_NAME


def child_age(birthdate: date | None, age_group: str | None, today: date) -> int | None:
    """만 나이. 생년월일이 없으면 연령 구분으로, 둘 다 없으면 None."""
    if birthdate is not None:
        before_birthday = (today.month, today.day) < (birthdate.month, birthdate.day)
        return max(0, today.year - birthdate.year - before_birthday)
    return _AGE_BY_GROUP.get(age_group or "")
