"""예스24 분류 문자열을 북콕 표준 카테고리 코드로 바꾼다 (Hono `mapYes24Category` 이전).

실제 응답의 `goodsSortNm`은 `국내도서-소설/시/희곡`처럼 `-`로 잇고, 문서의 경로 표기는
`국내도서>소설/시/희곡>한국소설`이다. 둘 다 받는다. 가장 깊은 분류부터 검사하고 판단이 안 되면
ETC. 원문은 호출하는 쪽이 `sourceCategory`로 함께 내려 규칙을 고쳐도 다시 분류할 수 있다.
"""

import re

from app.core.categories import DEFAULT_CATEGORY

_SEPARATOR = re.compile(r"[>-]")
_CHILD_YA = re.compile(r"어린이|유아|청소년|초등|학습")
# 키즈 앱에 보여도 되는 분류(키즈 앱 규칙, Edge `recommendations`의 KIDS_CATEGORY와 같다).
# CHILD_YA와 달리 '학습'은 넣지 않는다(성인 학습서가 섞인다)
_KIDS = re.compile(r"어린이|유아|초등|청소년")
_COMICS = re.compile(r"만화|라이트\s*노벨|웹툰")

# 앞의 규칙이 우선한다(예: '에세이'는 인문보다 먼저).
_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), code)
    for pattern, code in (
        (r"에세이|산문|^시$|시집|^시\s*/", "POEM_ESSAY"),
        (r"소설|희곡|문학", "NOVEL"),
        (r"자기\s*계발|성공|처세|심리\s*에세이", "SELF_DEV"),
        (r"경제|경영|재테크|투자|마케팅", "ECON_BIZ"),
        (r"역사|문화재|한국사|세계사", "HISTORY"),
        (r"과학|수학|물리|화학|생물|의학|천문", "SCIENCE"),
        (r"컴퓨터|프로그래|IT|모바일|인공지능", "IT"),
        (r"인문|철학|심리|교양|언어|한국어", "HUMANITIES"),
        (r"사회|정치|법|행정|교육|사회과학", "SOCIETY"),
        (r"예술|대중문화|음악|미술|영화|사진|건축|디자인", "ART"),
        (r"종교|기독교|불교|천주교|역학", "RELIGION"),
        (r"여행|취미|건강|요리|스포츠|레저|가정|육아|뷰티|패션", "TRAVEL_HOBBY"),
    )
)


def map_category(source: str | None) -> str:
    path = (source or "").strip()
    if not path:
        return DEFAULT_CATEGORY
    if _CHILD_YA.search(path):
        return "CHILD_YA"
    if _COMICS.search(path):
        return "COMICS"
    segments = [s.strip() for s in _SEPARATOR.split(path) if s.strip()]
    for segment in reversed(segments):
        for pattern, code in _RULES:
            if pattern.search(segment):
                return code
    return DEFAULT_CATEGORY


def is_kids_category(source: str | None) -> bool:
    """예스24 분류가 어린이·유아·초등·청소년인가. 분류가 없으면 키즈 도서로 보지 않는다."""
    return bool(source) and _KIDS.search(source or "") is not None
