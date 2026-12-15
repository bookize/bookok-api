# 설계 문서

> 1단계 독서 추천 서비스의 설계다. 이후 `bookok-api`는 웹·키즈 앱·성인 앱의 공용 백엔드가 됐고(#45), DB는 Neon에서 Cloud SQL로, 배포는 Cloud Run으로 옮겼다(`07-operations.md`). 공용 백엔드 구조는 `08-shared-db.md`, `09-shared-backend.md`.

## 개요

연령·분야(최대 3개)·분량·고민을 입력받아 정보나루 인기 대출 도서 중 고민에 맞는 N권을 고르고, 추천 이유·소장 도서관·구매 링크와 함께 보여주는 서비스

| 항목 | 결정 |
| --- | --- |
| 추천 도서 | N권(3권). 후보는 정보나루 인기 대출 목록 |
| 순위 | 고민과 후보 책(제목·소개·목차 앞부분)을 LLM 정밀 재순위(`llm_rerank`)로 3권 고르고, LLM으로 추천 이유 생성 |

## 서비스 흐름

| 입력 | 필수 | 값 |
| --- | --- | --- |
| 연령 | 필수 | 초등 / 청소년 / 20대 / 30대 / 40대 / 50대 / 60세 이상(정보나루 연령 코드, 읽는 사람 본인의 연령) |
| 분야 | 필수 | KDC 대분류, 최대 3개 |
| 분량 | 필수 | 200쪽 이하 / 201\~350쪽 / 351쪽 이상 / 상관없음 |
| 고민 | 필수 | 자유 입력 |
| 동네 | 선택 | 시군구 |

**화면 상태**

| 상황 | 화면 |
| --- | --- |
| 정상 | 상위 N권을 먼저 보여주고, 동네를 입력한 경우 책마다 소장 도서관과 대출 가능 여부를 표시('어제 기준') |
| 결과가 N권 미만 | 있는 만큼 보여주고, 넓힐 조건과 추가 권수를 제안 |
| 동네 미입력 / 소장처 없음 | "내 주변 도서관 확인" 안내로 유도 |
| LLM 장애 | • 고른 3권은 그대로, 이유는 템플릿 문장.&#32; |
| 외부 도서 API 장애 | • 예스24: 정보를 못 받은 책은 빼고 추천.&#32;<br>• 정보나루: 추천 불가 안내, 소장 안내는 '일시적으로 확인 불가' |
| 순위(LLM 재순위) 장애 | 대출순 3권과 템플릿 이유, 고민이 반영되지 않았음을 알림 |

## 도서 추천 흐름

요청마다 아래 6단계를 거친다. 순위 재순위(LLM)와 추천 이유 생성(LLM)을 각각 1회 부르고, 결과는 DB에 저장한다.

```mermaid
sequenceDiagram
    participant FE as 프런트
    participant API as FastAPI
    participant D4L as 정보나루
    participant Y24 as 예스24
    participant LLM
    participant DB as Neon DB
    FE->>API: POST /api/recommendations (고민)
    API->>LLM: 1. 고민 → 검색어 1~3개
    LLM-->>API: 검색어
    API->>Y24: 2. itemList(detail=Y) × 검색어 (병렬)
    Y24-->>API: 제목·소개·목차·쪽수
    Note over API: 3. 번갈아 담기·중복·수험서 제외(최대 30권)
    API->>LLM: 4. 고민 + 후보 K권 정밀 재순위 (llm_rerank)
    LLM-->>API: fit 점수(0~3) → 상위 3권
    API->>LLM: 5. 고민 + 3권 → 추천 이유
    LLM-->>API: 이유 3개 → 검사
    API->>DB: 요청·책 3행 저장
    API-->>FE: 3권·이유·requestId
    FE->>API: POST /api/recommendations/{id}/profile (성별·연령대·이메일)
    Note over FE,API: 프로필 저장이 실패해도 결과를 보여 준다
    Note over FE,API: 동네를 입력했고 책의 소장 도서관을 펼칠 때
    FE->>API: GET /api/books/{isbn}/libraries
    API->>D4L: 6. libSrchByBook + bookExist × 5
    API-->>FE: 소장 도서관·대출 가능 여부
```
장애 시: 검색어 LLM → 고민의 낱말로 검색 · LLM 재순위(`rank`) → 검색 결과 순 3권 · LLM 이유(`explain`) → 템플릿 이유 · 예스24 일부 검색 실패 → 남은 결과로

| 단계 | 하는 일 | 사용 |
| --- | --- | --- |
| 1. 검색어 | 고민에서 책 검색어 1\~3개(연령·성별·분야를 짐작해 덧붙이지 않음). 장애면 고민의 긴 낱말 3개 | LLM |
| 2. 후보 검색 | 검색어마다 15권 병렬 검색(초당 10회 이하). 소개·목차·쪽수가 함께 와서 책별 상세 조회는 하지 않는다 | 예스24 `itemList`(detail=Y) |
| 3. 후보 정리 | 검색어별 결과를 번갈아 담고, 같은 ISBN·같은 (서명, 저자)와 수험서·자격증·참고서·문제집·잡지를 빼 최대 K권(30권) | — |
| 4. 순위 | 고민과 후보(제목·소개·목차 앞부분)를 LLM 1회 호출로 정밀 재순위(`fit: 0~3`)해 상위 3권. 장애면 검색 결과 순 3권 | LLM (`gpt-4o-mini`) |
| 5. 추천 이유 | 고민과 3권 정보로 책마다 이유 생성 후 검사(입력에 없는 고유명사·숫자면 템플릿). 장애면 템플릿 이유 | LLM |
| 6. 소장 도서관 | 동네를 입력했고 사용자가 책의 소장 도서관을 펼칠 때, 소장 도서관 최대 5곳과 각 도서관의 대출 가능 여부 | 정보나루 `libSrchByBook`·`bookExist` |

- 연령·분야·분량은 입력받지 않는다(고민만). 분량은 고민에 "가볍게"처럼 적으면 재순위가 반영한다
- 결과 확인 전 받는 성별·연령대는 추천이 끝난 뒤 저장만 하고 후보·순위에는 쓰지 않는다
- 후보는 예스24 검색 결과에서만 나온다. 예전 정보나루 인기 대출 후보(연령·분야)는 고민만 받으면서 뺐다
- 방식 비교와 채택 이유는 부록 탭

## 아키텍처

```mermaid
flowchart LR
    WEB[웹 프런트엔드<br/>Next.js] -->|/api/*| API
    subgraph SRV[고정 IP 서버 1대 · nginx]
        API[FastAPI<br/>후보·쪽수 필터·유사도 순위·이유 검사]
    end
    API --> D4L[도서관 정보나루<br/>인기 대출·소장·대출 가능]
    API --> Y24[예스24 Open API<br/>쪽수·소개·표지·링크]
    API --> AI[임베딩·LLM API<br/>고민·소개 임베딩, 추천 이유]
    API --> DB[(Neon Postgres<br/>추천·피드백·클릭)]
```

- 고정 IP 서버 1대: 정보나루 하루 500건을 넘기려면 서버 IP 등록이 필요하다
- 캐시·벡터 저장 등 확장 계획은 부록 탭

## 데이터 모델

추천 결과, 피드백, 링크 클릭, 결과 확인 전 프로필을 Neon에 저장한다.

| 테이블 | 한 행 | 컬럼 |
| --- | --- | --- |
| `recommendation_request` | 추천 요청 | `request_id`(PK), `created_at`, `age_group`·`kdc`(text\[\])·`page_range`(고민만 받은 뒤로 null, 예전 행만 값), `concern`(90일 후 null), `selection`(`llm_rerank`/`search_order`, 예전 행은 `embedding`/`loan_order`도, 0권이면 null), `embedding_model`(임베딩 미사용으로 현재 null), `llm_model`, `result_count`, `latency_ms`, `degraded`(text\[\]) |
| `recommendation_item` | 보여준 책 | PK(`request_id`, `rank`), UNIQUE(`request_id`, `isbn`), `isbn`, `score`(적합도, 검색 결과 순 대체면 null), `reason`(LLM 이유는 90일 후 null), `reason_type`(`llm`/`template`) |
| `recommendation_feedback` | 책 1권 피드백 | PK·FK(`request_id`, `isbn`), `vote`(`like`/`already_read`/`dislike`), `created_at` |
| `recommendation_click` | 링크 클릭 | `click_id`(PK), FK(`request_id`, `isbn`), `target`(`buy`, 소장 도서관 링크 클릭은 제외), `created_at` |
| `recommendation_profile` | 결과 확인 전 프로필 | `request_id`(PK·FK), `gender`(`female`/`male`/`none`), `age_group`(정보나루 연령 코드), `email`(선택, 앱 출시 안내 후 `jobs/purge_emails.py`로 null), `created_at` |

- **저장 시점**: 결과를 만든 뒤 요청·책 행을 한 트랜잭션으로 쓰고 응답한다. DB 쓰기가 실패해도 추천은 돌려준다
- **피드백·클릭**: 피드백은 책당 1회(이미 있으면 409, 수정·취소 없음). 클릭은 누를 때마다 기록하고, `requestId`로 피드백과 묶어 보려고 GA4가 아닌 DB에 둔다
- **저장하지 않음**: 동네, IP, 사용자 식별자

## 기술 스택

| 영역 | 선택 |
| --- | --- |
| 프런트엔드 | Next.js(React, TypeScript) |
| 백엔드 | Python 3.12, FastAPI, httpx, SQLAlchemy 2(async)+asyncpg, Alembic, pytest, uv |
| API 계약 | FastAPI OpenAPI(`openapi.json`) → openapi-typescript로 프런트 타입 생성 |
| DB | Neon(Postgres) |
| 임베딩·LLM | 한국어 성능이 검증된 상용 API(팀 결정). 유사도 계산은 메모리에서(numpy) |
| 배포 | 고정 IP 서버 1대, Docker Compose(nginx, web, api) |
| 외부 데이터 | 정보나루·예스24 Open API(Open API 탭) |

## 프로젝트 구조

저장소 2개(이름은 예시). 계층이 아니라 기능 단위로 묶어, 에이전트에게 폴더 하나를 맡기고 그 폴더의 테스트로 확인한다. API 계약의 기준은 백엔드 OpenAPI다.

**백엔드** (`bookok-api`, FastAPI)

```text
bookok-api/
├─ CLAUDE.md                # 실행·테스트 명령, 의존 규칙, 금지 사항
├─ app/
│  ├─ main.py               # 기능 라우터 3개 등록
│  ├─ core/                 # 설정, DB 세션, 공통 오류 응답
│  │  └─ schema.py          # CamelModel: API 스키마 공통 베이스(camelCase 변환)
│  ├─ integrations/         # 외부 API(기능 간 공유)
│  │  ├─ data4library/      # client.py, fixtures/, test_client.py
│  │  ├─ yes24/             # 초당 10회 제한을 여기서 한 번만
│  │  └─ llm/               # 임베딩·채팅 클라이언트
│  └─ features/
│     ├─ recommendations/   # POST /api/recommendations
│     │  ├─ router.py, schemas.py
│     │  ├─ service.py      # 1~6단계 연결, 장애 시 대체
│     │  ├─ candidates.py   # 1 후보 조회
│     │  ├─ books.py        # 2~3 책 정보·쪽수 필터
│     │  ├─ rank.py         # 4 임베딩 유사도 3권
│     │  ├─ explain.py      # 5 추천 이유 생성·검사
│     │  ├─ repository.py, models.py
│     │  └─ tests/          # 단위 테스트 + eval/(평가 세트)
│     ├─ libraries/         # GET /api/books/{isbn}/libraries
│     │  ├─ router.py, schemas.py, service.py
│     │  └─ tests/
│     └─ engagement/        # POST /api/feedback, POST /api/clicks
│        ├─ router.py, schemas.py, service.py, repository.py, models.py
│        └─ tests/
├─ jobs/purge.py           # 90일 삭제(매일)
├─ jobs/purge_emails.py    # 앱 출시 안내 후 이메일 일괄 삭제(수동)
├─ migrations/             # Alembic
├─ deploy/                 # docker-compose.yml, nginx.conf
├─ openapi.json            # 생성물
└─ pyproject.toml          # uv
```

**프런트엔드** (`book-reco-web`, Next.js): 같은 기능 단위로 `features/`(recommend-form, results, libraries, engagement)와 `shared/`(API 클라이언트, OpenAPI 생성 타입)를 둔다.

- **의존 방향**: `features → integrations, core`만 허용하고 기능끼리는 import하지 않는다. `engagement`는 `recommendation_item`을 테이블 이름으로만 FK 연결한다
- **기능 단위 작업**: 테스트와 샘플 응답(`fixtures/`)은 코드 옆에 둔다. `pytest app/features/engagement`처럼 폴더 단위로 확인하고, 외부 API 없이 돌아간다
- **교체 지점**: `rank(concern, books, n) → picks`와 `explain(concern, picks) → reasons` 경계를 지키면 순위 방식을 바꿔도 다른 파일은 그대로다
- **배포**: nginx가 `/api/*`는 FastAPI로, 나머지는 `next start`로 넘긴다(같은 도메인이라 CORS 불필요)

## 팀이 결정할 내용

| 항목 | 선택지·초안 | 시점 |
| --- | --- | --- |
| 임베딩·LLM 모델, 요청당 비용 상한 | **확정(갱신)**: 임베딩 미사용, OpenAI `gpt-4o-mini` 단독(4단계 정밀 재순위 + 5단계 추천 이유 생성, `AI_BASE_URL`로 OpenRouter 호환). OpenAI 기본 API는 학습 미사용·오남용 모니터링 최대 30일 보관. **이 조건을 받아들이고** 고민 입력란 안내에 포함한다(0일 보관이 필요해지면 OpenRouter ZDR 또는 OpenAI ZDR 전환) | 개발 전 / R2 갱신 |
| 임베딩 입력 범위 | **확정**: 제목 + 소개(최대 700자) + 목차 앞부분(최대 300자), 책당 최대 1,000자(HTML 제거 후) | 개발 전 |
| 고민·이유 길이 상한 | **확정**: 고민 최대 500자(`schemas.py`, 넘으면 400), 추천 이유 300자 이내(넘으면 템플릿) | 개발 전 |
| 관련도 하한 | **갱신**: LLM 재순위 점수 환산 기준 `MIN_RELEVANCE_SCORE = 0.65`(`fit >= 2`) 미만인 책은 LLM에 보내지 않고 템플릿 이유 | 구현 중 |
| 소개가 없는 책 | **확정**: 제외하지 않고 제목(+목차)만으로 임베딩 | 개발 전 |
| 인기 대출 조회 기간 | 최근 1년(초안) / 3년 / 전체 | 개발 전 |
| 분야 여러 개 조회 | 분야별 호출 후 합침(확정, 역할분담 탭) | 구현 첫 주 |
| 메모리 캐시 | 첫 주 응답 시간 실측 후 | 구현 중 |
| NLK 쪽수 보완 | 예스24 쪽수 빈 비율 실측 후 | 구현 중 |
| 지연 목표 | 실측: 임베딩+LLM p95 약 5.1초(평가 세트, 외부 도서 API 제외). 목표는 전체 흐름 실측 후 | 구현 중 |
| 고민 보관 동의 | 안내 문구만 / 별도 동의 체크(법무 검토) | 출시 전 |

## 운영·검증

- **호출 한도**: 예스24 초당 10회 이하, 429면 1회 재시도. 정보나루는 고정 IP 등록(아키텍처)
- **장애 판단**: 외부 도서 API 3초, 임베딩·LLM 10초 무응답·오류면 1회 재시도 후 장애(화면은 화면 상태 표)
- **개인정보**: 고민 원문·LLM 이유는 DB에 90일 보관 후 매일 삭제 작업이 지우고, 로그에는 남기지 않는다. 고민 입력란 아래에 외부 처리(임베딩·LLM)와 90일 보관을 안내한다. 결과 확인 전 받는 이메일(선택)은 앱 출시 안내에만 쓰고 안내 발송 후 `jobs/purge_emails.py`로 한꺼번에 지운다(수집 화면에 이 보관 기간을 안내한다). 성별·연령대는 익명 집계용으로 남긴다. DB 접근은 서비스 계정과 지정 분석 담당자만, 임베딩·LLM API는 입력을 학습에 쓰지 않는 조건만 쓴다(제공사의 오남용 모니터링 보관 최대 30일은 허용하고 안내에 포함)

**수용 기준**

| 기능 | 수용 기준 |
| --- | --- |
| 입력 검증 | 연령·분량·분야·고민 중 하나라도 비면 요청 불가, 분야는 최대 3개 |
| 추천 결과 | 조건 위반 책 0권, N권(부족하면 화면 상태대로), 책마다 예스24 링크·출처 표기 |
| 고민 반영 | 책마다 고민과 연결된 이유, 책 정보에 없는 내용 0건 |
| 개인정보 | 로그에 고민 원문 없음, 90일 지난 고민·LLM 이유는 DB에서 지워짐 |
| 피드백·클릭 | 피드백 책당 1회, 클릭은 기록이 실패해도 이동을 막지 않음 |

**평가 세트**: 고민 예시 20\~30개(주제·연령·분야·분량 조합)로 순위 품질(유사도 상위 3권 적합도, 사서 등이 3단계 채점)과 이유 품질(책 정보에 없는 내용 0건)을 따로 재고, 조건 위반 0건과 지연을 확인한다.
