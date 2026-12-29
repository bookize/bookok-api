# bookok-api

북콕 공용 백엔드(FastAPI). 웹, 키즈 앱(`bookok-kids`), 성인 앱(`bookok`)이 모두 이 서비스 하나만 호출한다(#45). 계약의 기준은 코드와 `openapi.json`이다.

## 문서

- `docs/intent.md`: 무엇을 왜 만들고 무엇을 하지 않는지
- `docs/design.md`: 코드로 알 수 없는 결정과 이유. 추천, 외부 약관, 인증, 탈퇴, DB 역할을 바꾸기 전에 읽는다
- `docs/operations.md`: GCP 구성, 배포, 되돌리기, 운영 절차
- 코드나 `openapi.json`에서 보이는 것은 문서에 옮겨 적지 않는다. 진행 상태와 남은 일은 이슈에만 쓴다. 문서를 더 만들지 않는다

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

- `app/modules/{common,web,bookok,kids}/`: 모듈별 하위 기능(`<기능>/router, schemas, service, 단계 파일, tests`)을 한 폴더에 둔다
  - `common`: `account`, `auth`(웹 카카오 로그인), `books`, `categories`, `libraries`
  - `web`: `recommendations`, `engagement` (`app/modules/web/db.py`가 `WEB_DATABASE_URL` Neon DB 연결을 담당한다. 코어 DB로 폴백하지 않고, 웹 경로를 여는 앱은 이 값 없이 시작하지 않는다)
  - `bookok`: `records`, `stats`, `goals`, `librarian`
  - `kids`: `children`, `read_books`, `reading_goals`, `reading_insights`, `scraps`, `reviews`, `catalog`, `recommendations`, `librarian`, `literacy`, `community`, `popups`, `admin` (`app/modules/kids/store.py`가 Cloud SQL 연결을 담당하고 `KIDS_CLOUDSQL_ENABLED`가 꺼져 있으면 503. 꺼져 있는 동안 자녀 조회·수정만 Supabase(`supabase.py`)를 읽는다. 하위 기능이 함께 쓰는 도서 처리·커서는 `books.py`·`cursor.py`)
- `app/integrations/<외부 API>/`: 모듈끼리 공유하는 외부 API 클라이언트와 `fixtures/`
- `app/core/`: 설정, 공통 스키마(`CamelModel`), 오류(`UpstreamUnavailable`), 공통 인증·DB(`docs/design.md`)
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
