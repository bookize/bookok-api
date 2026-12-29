# bookok-api

북콕 공용 백엔드(FastAPI). 웹, 키즈 앱(`bookok-kids`), 성인 앱(`bookok`)이 모두 이 서비스 하나만 호출한다(#45). 계약의 기준은 코드와 `openapi.json`이다.

## 무엇을 만드나

읽을 책을 고르지 못하는 사람의 고민을 듣고, 맞는 책을 이유와 함께 고르고, 빌리거나 살 수 있는 곳까지 잇는다. 웹은 로그인 없는 추천, 성인 앱은 독서 기록, 키즈 앱은 보호자가 쓰는 자녀 독서 기록·문해력 진단이 중심이다. 기능을 바꿀 때 아래를 지킨다.

- 추천은 고민만 받는다. 연령·분야·분량을 묻거나 짐작해 덧붙이지 않는다. 동네는 소장 도서관을 찾을 때만 쓴다
- 추천 이유는 확인된 책 정보에만 근거한다. 맞지 않는 책을 억지로 연결하지 않고, 고민이 반영되지 않았으면 알린다
- 웹 추천·피드백·클릭은 익명이다. 로그인한 회원이 추천을 받아도 회원과 연결하지 않는다
- 하지 않는 것: 전자책·오디오북·해외 원서 추천, 도서 판매와 결제, 외부 도서 정보로 자체 도서 DB 만들기

## 일하는 방식

- 의도는 GitHub 이슈가 원본이다. 작업을 시작하기 전에 `.github/ISSUE_TEMPLATE/intent.md` 형식으로 올리고(작은 수정은 항목마다 한 줄), 결정이 바뀌면 댓글만 달지 말고 본문도 고친다. 공개 저장소라 올리기 전에 초안을 사용자에게 확인받는다
- 브랜치 이름에 이슈 번호를 넣고(`feat/123-이름`) PR 본문에 이슈를 연결한다. 연결된 이슈가 없으면 `.claude/hooks/require_intent_issue.py`가 파일 수정과 커밋을 막는다
- 설계와 고른 이유는 PR 본문에 쓴다. 써 봐야 아는 것은 기본 꺼짐이나 draft PR로 먼저 만들어 본다
- 되돌리기 어려운 변경(DB 스키마·데이터 이관, 인증·탈퇴, 회원·아동 데이터, 이미 배포된 앱이 쓰는 API 계약, 약관)은 구현하기 전에 이슈에서 설계를 합의한다
- 병합한 뒤에도 유효한 결정만 `docs/design.md`에 남긴다. 한 파일에만 해당하는 이유는 그 코드의 주석에 쓴다. 코드나 `openapi.json`에서 보이는 것과 진행 상태는 문서에 적지 않는다. `CLAUDE.md`와 `docs/*.md`는 각각 200줄을 넘기지 않는다(훅과 테스트가 막는다)

## 먼저 읽을 것

| 바꾸는 것 | 읽을 곳 |
|---|---|
| 추천의 흐름·프롬프트·순위 | [추천](docs/design.md#추천) |
| 예스24·정보나루 호출, 도서 정보 저장 | [외부 데이터와 약관](docs/design.md#외부-데이터와-약관) |
| 로그인, 회원 찾기, 카카오·Apple | [인증](docs/design.md#인증) |
| 회원 데이터 쿼리, 테이블, RLS, DB 역할 | [본인 데이터](docs/design.md#본인-데이터), [도서·키즈 데이터](docs/design.md#도서키즈-데이터) |
| 탈퇴, 삭제 작업, 보관 기간 | [탈퇴와 삭제](docs/design.md#탈퇴와-삭제) |
| 배포, 환경변수, GCP, 키즈 이관 작업 | [운영](docs/operations.md) |

## 명령

- 설치: `uv sync`
- 린트·포맷: `uv run ruff check . && uv run ruff format --check .`
- 타입 체크: `uv run ty check`
- 테스트: `uv run pytest` (기능 하나만: `uv run pytest app/modules/web/recommendations`)
- 실행: `uv run uvicorn app.main:app --reload`
- OpenAPI 재생성: `uv run python -m app.openapi_export` (API 스키마를 바꾸면 필수, 테스트가 확인)
- DB 마이그레이션:
  - 코어/키즈(Cloud SQL, `DATABASE_URL`): `uv run alembic upgrade head`
  - 웹(Neon Postgres, `WEB_DATABASE_URL`): `uv run alembic -n alembic_web upgrade head`
- 90일 삭제: `uv run python -m jobs.purge` (매일 1회, `WEB_DATABASE_URL` 필수. 실제 DB에 적용되니 로컬 실행 주의)
- 탈퇴 삭제: `uv run python -m jobs.delete_accounts` (매일 1회, 실제 회원·Firebase 계정을 지우니 로컬에서 실행하지 않는다)
- 키즈 이관: `uv run python -m jobs.migrate_kids --source <복원한 키즈 백업 DB> [--apply]` (운영 이관이 끝나 다시 실행하지 않는다)
- 키즈 회원 Firebase 가져오기: `uv run python -m jobs.import_kids_firebase --source <복원한 키즈 백업 DB> [--apply --tenant <id> | --apply --production]` (#53, 기본은 Firebase를 부르지 않는 시험 실행. 리허설은 테스트 테넌트, `--production`은 실제 Firebase 계정을 만든다)

## 구조와 의존 규칙

- `app/modules/{common,web,bookok,kids}/`: 모듈별 하위 기능을 한 폴더에 둔다(`router`, `schemas`, `service`, `tests`). `bookok`이 성인 앱이다
- `web`은 Neon(`WEB_DATABASE_URL`), 나머지는 Cloud SQL(`DATABASE_URL`)을 쓴다. `web`은 코어 DB로 폴백하지 않는다
- 키즈 기능은 `app/modules/kids/store.py`의 트랜잭션으로만 DB를 쓴다. `KIDS_CLOUDSQL_ENABLED`가 꺼져 있으면 503이고, 자녀 조회·수정만 Supabase를 읽는다
- `app/integrations/<외부 API>/`: 모듈끼리 공유하는 외부 API 클라이언트와 `fixtures/`
- `app/core/`: 설정, 공통 스키마(`CamelModel`), 오류(`UpstreamUnavailable`), 공통 인증·DB
- 허용 방향은 `modules → integrations, core`와 `integrations → core`뿐. 모듈 간(`app.modules.<A>` ↔ `app.modules.<B>`) 및 같은 모듈 안 하위 기능 간 import는 금지한다(`tests/test_architecture.py`). `web` 모듈은 통합 회원·인증·코어 DB(`app/core/auth.py`, `app/core/users.py`, `app/core/db.py` 세션 등)에서 격리된다
- 정식 경로는 모두 `/api/v1/`로 시작하며 `openapi.json`에는 `/api/v1/*`만 노출된다(전환기 구버전 `/api/*` 별칭은 `Deprecation: true` 응답 헤더와 함께 `include_in_schema=False`로 유지). 키즈 데이터는 `/api/v1/kids/*`(구 `/api/kids/*`, `app/modules/kids/`)에서만 다룬다

## 계약

- 추천 기능(`app/modules/web/recommendations/`)의 단계 함수 시그니처와 `schemas.py`의 타입은 BE 3명이 합의해서만 바꾼다. 이 규칙은 추천 기능에만 적용한다
- 내부 타입은 snake_case, API 스키마는 `CamelModel`을 상속해 camelCase로 나간다. 라우터는 항상 `response_model`을 쓴다
- 외부 API 실패는 `UpstreamUnavailable(source)`로 알리고, 대체(검색순 3권 등)는 각 기능의 `service.py`에서만 한다
- `explain`은 예외를 던지지 않는다(실패하면 템플릿 이유)

## 하지 말 것

- 고민 원문(`concern`)을 로그에 남기지 않는다 (DB 엔진은 `hide_parameters=True` 사용)
- 회원·자녀 데이터(이름, 생년월일, 독서 기록, 진단 결과)와 회원 id를 로그에 남기지 않는다. 개발·확인에는 테스트 계정만 쓰고 실제 회원 데이터를 조회하지 않는다
- 성인 기능에서 `kids` 스키마 테이블을 읽거나 쓰지 않는다
- 옛 키즈 앱이 Supabase를 쓰는 동안(#52, #113) Supabase의 스키마·RLS·역할·설정을 바꾸지 않는다. 운영 중인 키즈 앱에 영향을 주지 않기 위해서다
- 예스24 데이터(제목·소개·목차·표지)와 임베딩 벡터를 DB에 저장하지 않는다(약관)
- 정보나루 `bookImageURL`을 쓰지 않는다(영리·AI 이용 금지)
- `openapi.json`을 손으로 고치지 않는다
- API 키를 커밋하지 않는다(`.env`, 예시는 `.env.example`)
