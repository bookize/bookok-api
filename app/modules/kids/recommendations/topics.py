"""관심사 9종과 정보나루 조회 조건(키즈 Edge `recommendations`의 INTEREST_CONFIG 이전).

id는 키즈 앱 `interestTopics.ts`와 `children.preferred_topics`에 저장된 값과 같아야 한다.
"""

from dataclasses import dataclass

MAX_INTERESTS = 3


@dataclass(frozen=True)
class Topic:
    label: str
    kdc: str  # 정보나루 연령별 인기대출(loanItemSrch)의 KDC 대분류
    keywords: tuple[str, ...]  # 제목·분류에 들어 있으면 관련 도서로 본다
    search: tuple[str, ...]  # 정보나루 키워드 검색(srchBooks) 검색어


TOPICS: dict[str, Topic] = {
    "insect": Topic(
        "곤충",
        "4",
        ("곤충", "벌레", "나비", "개미", "딱정벌레", "잠자리", "매미", "사마귀"),
        ("곤충 어린이", "곤충 도감"),
    ),
    "animal": Topic(
        "동물",
        "4",
        ("동물", "강아지", "고양이", "곰", "토끼", "공룡", "새", "물고기"),
        ("동물 어린이", "동물 그림책"),
    ),
    "friendship": Topic(
        "우정", "8", ("친구", "우정", "단짝", "함께"), ("친구 우정 동화", "친구 그림책")
    ),
    "family": Topic(
        "가족",
        "8",
        ("가족", "엄마", "아빠", "할머니", "할아버지", "형제", "동생", "누나", "오빠"),
        ("가족 동화", "가족 그림책"),
    ),
    "emotion": Topic(
        "감정",
        "8",
        ("감정", "마음", "기분", "화", "슬픔", "기쁨", "눈물", "용기"),
        ("감정 마음 그림책", "마음 동화"),
    ),
    "adventure": Topic(
        "모험",
        "8",
        ("모험", "탐험", "여행", "보물", "비밀", "마법"),
        ("모험 동화", "모험 그림책"),
    ),
    "science": Topic(
        "과학",
        "4",
        ("과학", "실험", "우주", "지구", "원리", "탐구", "로봇"),
        ("어린이 과학", "과학 동화"),
    ),
    "school": Topic(
        "학교생활",
        "8",
        ("학교", "입학", "선생님", "교실", "학급", "방학"),
        ("학교 동화", "학교생활 그림책"),
    ),
    "career": Topic(
        "진로",
        "3",
        ("직업", "진로", "꿈", "되고 싶", "일터", "의사", "소방관"),
        ("직업 어린이", "직업 그림책"),
    ),
}


def parse_interests(raw: list[str] | None) -> list[str]:
    """저장값에서 알려진 관심사 id만 순서대로 최대 3개(옛 온보딩의 라벨 문자열 등은 무시)."""
    return list(dict.fromkeys(i for i in raw or [] if i in TOPICS))[:MAX_INTERESTS]
