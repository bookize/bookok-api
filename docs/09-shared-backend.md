# 공용 백엔드 기반 (인증·회원·키즈 API 경계)

`bookok-api`가 웹, 키즈 앱, 성인 앱의 로그인 요청을 받기 위한 설계다(#48). DB 구조는 [`08-shared-db.md`](08-shared-db.md)를 따른다. **구현 전 설계이며, 코드가 들어오면 코드가 기준이다.** 이름과 경로가 바뀌면 이 문서와 #48에 함께 알린다.

## 전제(확정)

| 항목 | 내용 | 근거 |
|---|---|---|
| 백엔드 | 모든 클라이언트가 `bookok-api` 하나만 호출한다 | #45 |
| 로그인 | Firebase Auth. 키즈 앱이 옮기기 전(#53)까지는 Supabase 로그인 토큰도 받는다 | #48, #53 |
| 회원 id | 이관 회원은 `users.id = Supabase auth.users.id`, Firebase uid도 같은 값(#53). 전환기에는 `firebase_uid`가 null이고 Supabase 토큰의 `sub`로 회원을 찾는다 | #47 결정 2 |
| 키즈 데이터 접근 | `/api/v1/kids/*` API 계층 + `kids` 스키마와 요청마다 `SET LOCAL ROLE` + 본인 데이터 RLS(`app.user_id`) | #47 결정 3 |
| 운영 중인 키즈 앱 | 이관이 끝날 때까지 영향을 주지 않는다. Supabase의 스키마·RLS·역할·설정은 바꾸지 않는다 | 2026-12-11 |
| 추천 계약 | BE 3명 합의 규칙(`05-roles.md`)은 추천 기능에만 적용한다. 공용 백엔드의 다른 기능은 일반 PR 리뷰로 바꾼다 | #48 |

## 1. 요청 처리 흐름

```mermaid
sequenceDiagram
    participant C as 클라이언트
    participant API as bookok-api
    participant DB as Cloud SQL
    participant SB as Supabase Postgres(전환기)

    C->>API: Authorization: Bearer <ID 토큰><br/>(키즈는 X-Firebase-AppCheck도)
    API->>API: 토큰 검증(iss로 Firebase·Supabase 구분)
    API->>DB: 인증 트랜잭션(짧게, SET LOCAL ROLE api_core)<br/>users 조회·생성, deleted_at 확인
    alt 성인·공통 경로
        API->>DB: BEGIN, SET LOCAL ROLE api_core, app.user_id 설정
    else /api/v1/kids/* (#52 이후)
        API->>DB: BEGIN, SET LOCAL ROLE api_kids, app.user_id 설정
    else /api/v1/kids/* (#52 전)
        API->>SB: BEGIN, SET LOCAL ROLE authenticated, request.jwt.claims 설정
    end
```

## 2. 인증

### 토큰

| 토큰 | 구분 | 검증 | 회원 찾기 |
|---|---|---|---|
| Firebase ID 토큰 | `iss = https://securetoken.google.com/<프로젝트>` | PyJWT, RS256. Google 공개 키(JWKS)를 비동기로 받아 `Cache-Control` 동안 캐시하고, 모르는 `kid`로는 1분에 한 번만 다시 받는다. aud는 프로젝트 ID(`bookok-491905`), `auth_time` 필수. `firebase-admin`은 계정 삭제·App Check에만 쓴다(PR 4·5) | `users.firebase_uid` |
| Supabase 액세스 토큰(전환기) | `iss = https://<프로젝트>.supabase.co/auth/v1` | PyJWT. 서명 키가 JWKS인지 레거시 HS256 비밀키인지는 프로젝트 설정을 보고 정한다 | `users.id = sub` |

- 서명을 검증하기 전에는 `iss`로 검증기만 고르고, 다른 값은 믿지 않는다.
- 토큰이 없거나 검증에 실패하면 401 `unauthorized`.
- Supabase 토큰 검증은 #53에서 키즈 앱 전환과 강제 업데이트가 끝나면 끈다.

### 회원 조회와 가입 처리

- 인증 의존성(`get_current_user`)은 경로와 관계없이 **별도의 짧은 트랜잭션을 `api_core` 역할로** 열어 `users`를 조회·생성하고 `deleted_at`을 확인한 뒤 커밋한다. 키즈 경로라도 같다. `api_kids`에는 `users` INSERT 권한이 없기 때문이다. 기능의 트랜잭션은 그다음에 경로별 역할로 따로 연다.
- `users`에는 RLS를 걸지 않는다. 회원을 찾는 시점에는 아직 `app.user_id`를 모르고, `firebase_uid`로 찾아야 하기 때문이다. `users`는 역할 권한(`api_kids`는 SELECT만)과 앱 코드의 회원 조건으로 막는다.
- 처음 들어온 회원은 `users`에 행을 만든다. 키즈 Supabase의 가입 트리거(`handle_new_user*`)를 대신한다. 동시에 두 요청이 와도 하나만 생기도록 `INSERT ... ON CONFLICT DO NOTHING` 후 다시 조회한다.

| 토큰 | 새 행 |
|---|---|
| Supabase | `id = sub`, `firebase_uid = null`, `auth_provider`는 토큰의 제공자 |
| Firebase | 아래 순서로 찾고, 모두 없을 때만 새 행을 만든다. `uid`가 UUID 형식이면 `id = uid`, 아니면 `gen_random_uuid()`. `firebase_uid = uid` |

Firebase 토큰의 회원 찾기 순서:

1. `users.firebase_uid = uid`
2. 없고 `uid`가 UUID 형식이면 `users.id = uid AND firebase_uid IS NULL`인 행을 찾아 `firebase_uid = uid`로 연결한다. 이관 회원은 #53에서 uid를 Supabase id와 같은 값으로 가져오므로(#47 결정 2), 전환기에 Supabase 토큰으로 만들어진 행이나 #52로 옮겨진 행이 이 단계에서 이어진다. Firebase uid는 클라이언트가 정할 수 없고(Firebase 또는 서버가 만든 카카오 커스텀 토큰이 정함) 일반 가입 uid는 UUID 형식이 아니라 다른 회원 행에 잘못 연결되지 않는다.
3. 둘 다 없으면 새 행. `uid`가 UUID 형식(이관 회원)이면 `id = uid`로 만든다. 그래서 #52보다 먼저 Firebase로 처음 로그인한 이관 회원의 행도 원래 id를 갖고, 이후 #52 이관이 `ON CONFLICT (id)`로 같은 행에 합쳐진다.

- 2번과 3번 덕분에 #52·#53의 순서, 전환기 행이 있는지와 관계없이 같은 사람의 행이 둘로 갈라지지 않는다. 이관 회원의 `users.id`는 언제나 Supabase id다. 가져오기 뒤 일괄로 `firebase_uid = id::text`를 채워도 된다(2번과 결과가 같다).
- 전환기에 만들어진 행이 있을 수 있으므로 #52 이관 스크립트는 `users`를 `ON CONFLICT (id)`로 넣는다. 닉네임 등은 이관 값으로 갱신하고 `firebase_uid`는 이미 값이 있으면 덮어쓰지 않는다(`COALESCE(users.firebase_uid, EXCLUDED.firebase_uid)`).
- 이관 대상이 아닌 회원은 `08-shared-db.md` 2장의 기준 하나로 판정한다: Supabase `auth.users`에 없거나(그사이 기존 `delete-account`로 탈퇴), `profiles`의 `is_active`·`unlinked_at`이 탈퇴 상태인 회원.
  - #53은 이 회원을 Firebase로 가져오지 않는다.
  - #52는 이 회원을 옮기지 않고, 전환기에 만들어진 이 회원의 `users` 행도 지운다.
- 약관 동의(`user_consents`)는 가입 처리와 별도 API로 받는다. 동의 흐름은 #47 추천안(계정 공통 + 서비스별 두 단계)을 따른다.

### 웹 카카오 로그인 (#119)

`POST /api/v1/auth/kakao`(`app/modules/common/auth/`, 요청·응답은 `03-api-spec.md`). `oidc.kakao`의 클라이언트 ID는 키즈 앱의 네이티브 앱 키 하나라서, 웹은 서버가 카카오를 확인하고 커스텀 토큰을 발급한다. **`oidc.kakao`의 클라이언트 ID를 REST API 키로 바꾸거나 제공업체를 지우지 않는다**(키즈 앱 로그인이 막히고 이관 회원의 연결이 끊긴다).

1. 코드를 카카오 토큰으로 바꾸고 ID 토큰을 검증한다: 서명(JWKS, RS256), `iss`, `aud`(REST API 키), `exp`, `nonce`. 회원번호는 `sub`
2. `accounts:lookup`으로 `oidc.kakao` + 회원번호가 연결된 계정을 찾는다. 없으면 `accounts:batchCreate`로 그 연결을 넣어 만들고(이메일 없음, 덮어쓰지 않음) **다시 찾은 계정**을 쓴다. 앱이 그사이 먼저 만들었으면 그 계정이 된다
3. `disabled` 계정이면 403. 아니면 IAM `signJwt`로 커스텀 토큰을 서명한다(키 파일 없음)

- 웹에서 처음 가입한 회원의 uid는 `uuid5(고정 namespace, "kakao:" + 회원번호)`다. UUID 형식이라 `users.id`도 같은 값이 된다. Supabase id(uuid4)와 버전으로 구분되어, 탈퇴할 때 Supabase 계정 삭제는 하지 않는다. namespace는 바꾸지 않는다.
- 커스텀 토큰 로그인의 ID 토큰은 `sign_in_provider`가 `custom`이다. `firebase.identities`에 `oidc.kakao`가 있으면 `kakao`로 본다.
- 카카오 앱이 다르면 회원번호도 다르다. 네이티브 앱 키와 REST API 키는 같은 카카오 앱의 것이어야 한다.

### 키즈 회원 Firebase 가져오기 (#53)

`jobs/import_kids_firebase`가 키즈 Supabase 덤프의 `auth.users`를 Identity Platform에 넣는다(`accounts:batchCreate`).

| 항목 | 규칙 |
|---|---|
| uid | Supabase `auth.users.id` 문자열 그대로. 위 2번 단계로 `users.id`와 이어진다 |
| 이메일·비밀번호 | 이메일은 소문자로, `email_confirmed_at`이 있으면 인증됨. `$2a$` bcrypt 해시를 그대로 넣는다(`hashAlgorithm=BCRYPT`) |
| 소셜 | `identities.provider_id`를 공급자 고유 ID(`rawId`)로 연결: `google` → `google.com`, `apple` → `apple.com`, `kakao` → `oidc.kakao` |
| 빼는 회원 | 위 이관 대상이 아닌 회원(탈퇴 상태), `auth.users.deleted_at`이 있는 회원, 공용 API 삭제 목록(`account_deletion_tasks`)에 있거나 탈퇴 유예 중(`users.deleted_at`)인 회원 |
| 멈추는 경우 | 알 수 없는 제공자, bcrypt가 아닌 해시, 로그인할 방법이 없는 회원, 같은 이메일·공급자 ID가 둘. 아무것도 넣지 않는다 |
| 다시 실행 | 이미 있는 uid는 건너뛰고 덮어쓰지 않는다(`allowOverwrite=false`, `sanityCheck=true`). 넣은 뒤 다시 조회해 회원 수와 로그인 방법별 연결 수를 확인한다 |

- 기본은 원본만 읽는 시험 실행이다. `--apply --tenant <id>`는 리허설용 테넌트에, `--apply --production`은 운영 프로젝트에 넣는다(`DATABASE_URL` 필수).
- 로컬에서는 `FIREBASE_ADMIN_ACCESS_TOKEN=$(gcloud auth print-access-token)`으로 토큰을 준다(Firebase Authentication Admin 권한). 없으면 Cloud Run 메타데이터 서버에서 받는다.
- 출력은 건수와 오류 종류뿐이다(이메일·uid·번호는 `*`로 가린다).
- 리허설에서 확인할 것: 들어간 회원 수, `oidc.kakao` 연결이 들어가는지(확인 출력의 `oidc.kakao` 건수, 안 들어가면 카카오 회원은 첫 로그인 때 서버가 카카오 고유 ID로 연결해야 한다). 실제 회원으로 로그인해 보지 않는다.
- 리허설 테넌트에는 실제 회원 이메일이 들어가므로 확인이 끝나면 테넌트를 지운다.

### 인터페이스(예정)

```python
# app/core/auth.py
@dataclass(frozen=True)
class AuthUser:
    id: UUID
    firebase_uid: str | None  # 전환기 Supabase 회원은 None
    is_admin: bool

async def get_current_user(...) -> AuthUser  # 401 unauthorized, 403 account_deleted
CurrentUser = Annotated[AuthUser, Depends(get_current_user)]

# 라우터에서
@router.get("/api/v1/reading-records", response_model=list[ReadingRecordOut])
async def list_records(user: CurrentUser) -> list[ReadingRecordOut]: ...
```

- `users` ORM 모델은 `app/core/users.py`에 둔다. 모든 기능이 쓰므로 기능 폴더에 두면 기능 간 import가 생긴다.
- 회원 id(`AuthUser.id`)는 로그에 남기지 않는다.

## 3. 경로와 권한

### 경로

정식 경로는 `/api/v1/*`이며, `openapi.json`에도 `/api/v1/*`만 노출한다. 클라이언트 전환 기간 동안 구버전 `/api/*` 별칭은 `Deprecation: true` 응답 헤더를 붙여 임시로 유지한다.

| 접두어 | 용도 | 폴더 | DB 역할 |
|---|---|---|---|
| `/api/v1/kids/*` | 키즈 데이터(자녀, 키즈 독서 기록, 문해력, 키즈 커뮤니티) | `app/modules/kids/` | `api_kids` |
| `/api/v1/me`, `/api/v1/me/*` | 계정 공통(내 정보, 약관 동의, 탈퇴·복구). 세 클라이언트가 같은 API를 부른다 | `app/modules/common/account/` | `api_core` |
| 그 밖의 `/api/v1/*` | 성인 앱 기능(`app/modules/bookok/`), 공통 도서·카테고리·도서관(`app/modules/common/`), 웹 추천·참여(`app/modules/web/`) | `app/modules/{bookok,common,web}/` | `api_core` (단 `web` 모듈은 `WEB_DATABASE_URL` Neon DB만 쓰고 역할 전환 미적용, 코어 DB로 폴백하지 않음) |

### 본인 데이터 검사

세 겹으로 막는다. 기준은 앱 코드이고 나머지는 방어선이다.

1. **앱 코드**: 모든 회원 데이터 쿼리에 `user_id = user.id`(자녀는 `parent_id`) 조건을 넣는다. 다른 회원의 행은 404 `not_found`로 답해 존재 여부를 알리지 않는다.
2. **RLS**: 요청 트랜잭션이 `set_config('app.user_id', <id>, true)`를 건다. 회원 데이터 테이블의 정책이 이 값과 비교한다(`08-shared-db.md` 3장). 비로그인 요청은 값이 비어 회원 데이터 행이 보이지 않는다.
3. **DB 역할**: 트랜잭션마다 `SET LOCAL ROLE`. 성인·공통 경로는 `api_core`라 `kids` 스키마에 권한이 없다. 앱 로그인 역할은 자기 권한이 없어서 역할을 거는 것을 잊으면 권한 오류로 끝난다.

- 역할과 `app.user_id`는 트랜잭션 헬퍼 `db.transaction(role="api_core", user_id=None)`가 건다(`app/core/db.py`). 키즈 기능만 `role="api_kids"`를 넘기고, 로그인 회원 데이터를 다루면 `user_id=user.id`를 넘긴다. 기능 코드는 직접 `SET ROLE`을 쓰지 않는다.
- 이 동작은 설정 `DB_ROLE_SWITCH`(기본 꺼짐)가 켜져 있을 때만 한다. 꺼져 있으면 지금처럼 로그인 사용자 그대로 쿼리한다. 운영 DB에 역할과 권한 없는 로그인 사용자를 준비한 뒤에 켠다(8장).
- RLS를 건 테이블(마이그레이션 `0005`): `user_consents`, `book_scraps`(직접 입력 도서 소유 검사 포함), `books`(직접 입력 도서는 만든 회원만 보고 만든다), `kids.children`. 이후 `0007`이 성인 기록 2개, `0009`가 `kids.read_books`·`kids.reading_goals`·`kids.literacy_assessments`·`kids.guardian_consents`(자녀·직접 입력 도서 소유 검사 포함)에 건다. `users`·`categories`·추천 테이블에는 걸지 않는다.
- RLS는 테이블 주인에게 적용되지 않는다(FORCE 하지 않음). 그래서 주인 사용자로 접속하는 지금 운영 서버는 `0005`를 적용해도 동작이 같다.
- 테스트용 SQLite에서는 역할 설정을 건너뛴다. 역할·RLS는 Postgres 테스트(`tests/postgres`, `TEST_DATABASE_URL`이 있을 때만, CI는 Postgres 16 서비스)로 확인한다.

## 4. 앱 구분

같은 Firebase 계정이라 ID 토큰만으로는 키즈 앱과 성인 앱을 구분할 수 없다.

| 방법 | 효과 | 한계 |
|---|---|---|
| A. 경로(`/api/v1/kids/*`) | 성인 앱 화면과 코드 경로에 아동 데이터가 섞이지 않는다 | 같은 토큰으로 `/api/v1/kids/*`를 직접 부르면 막지 못한다 |
| B. `X-App` 헤더(`kids`, `adult`, `web`) | 동의 이력의 `app` 값, 통계 | 위조할 수 있어 보안 수단이 아니다 |
| C. Firebase App Check | 토큰의 `sub`(Firebase 앱 ID)로 어느 앱인지 서버가 검증한다. 스크립트 호출도 막는다 | 앱마다 App Attest(iOS), Play Integrity(Android), 웹은 reCAPTCHA Enterprise 설정이 필요하다 |
| D. 앱별 Firebase 프로젝트 | 확실히 구분된다 | 같은 계정 결정(#47)과 맞지 않아 쓰지 않는다 |

**결정: A + B + C를 단계적으로.** App Check는 `/api/v1/kids/*`에만 요구하고 성인 앱 경로에는 요구하지 않는다.

| 단계 | 언제 | 하는 일 | 키즈 앱 영향 |
|---|---|---|---|
| 0. 서버 준비 | #48 | `X-Firebase-AppCheck` 헤더를 App Check 공개키(JWKS)로 검증하고(PyJWT, `app/core/app_check.py`), 앱 ID를 키즈·성인·웹에 대응한다(`FIREBASE_PROJECT_NUMBER`, `APP_CHECK_APP_IDS`). 모드 `APP_CHECK_MODE_KIDS` = `off`·`log`·`enforce`, 운영 기본값 `off`. 테스트로 세 모드를 확인한다 | 없음 |
| 1. 앱에 붙이기 | #50, #53 | Firebase 콘솔에 앱 등록, 키즈 앱(App Attest, Play Integrity)과 웹(reCAPTCHA Enterprise)이 `/api/v1/kids/*` 호출에 헤더를 보낸다. 시뮬레이터·로컬은 디버그 토큰 | 새 버전부터 헤더를 보낸다 |
| 2. 관찰 | 새 버전 배포 후 | `log`: `/api/v1/kids/*` 요청 중 유효한 키즈 토큰 비율만 센다(회원 id는 남기지 않음). 헤더가 없어도 통과 | 없음 |
| 3. 강제 | 강제 업데이트 기준 버전이 퍼진 뒤 | `enforce`: 키즈 앱·웹 앱 ID만 통과. 성인 앱 ID는 403 `app_not_allowed`, 토큰이 없거나 잘못되면 401 `app_check_required` | 옛 버전은 막힌다(그래서 강제 업데이트 뒤에 켠다) |

- 모드는 설정값이라 문제가 생기면 배포 없이 `log`로 되돌린다.
- #48 완료 조건의 "일반 앱 요청으로는 접근되지 않는다"는 두 테스트로 확인한다: `enforce`에서 성인 앱 ID가 403을 받는다, `api_core` 역할로는 `kids` 테이블을 읽지 못한다. 실서버에서 `enforce`를 켜는 일은 3단계(#50)로 넘긴다.

## 5. 전환기 키즈 데이터 (#52 전)

키즈 데이터는 #52까지 Supabase에 있다. 운영 중인 키즈 앱에 영향을 주지 않는 것이 우선이다.

- **연결**: Supabase Postgres에 두 번째 엔진으로 붙는다. 주소는 Secret Manager(`SUPABASE_DATABASE_URL`). Supavisor 풀러의 **세션 모드**(포트 5432)를 거친다. 트랜잭션 모드(6543)는 `SET LOCAL`과 준비된 문장이 섞여 쓰지 않는다. `pool_size=2`, `max_overflow=0`, `pool_timeout=5`, 트랜잭션마다 `statement_timeout=5s`로 앱의 연결 한도를 빼앗지 않는다(`app/modules/kids/supabase.py`).
- **로그인 계정**: Supabase가 만든 `postgres` 사용자를 쓴다. 이미 `authenticated` 역할의 멤버라 Supabase 쪽에 역할·권한을 새로 만들 필요가 없다.
- **권한**: 트랜잭션마다 `SET LOCAL ROLE authenticated`와 `request.jwt.claims`(`sub`, `role`)·`request.jwt.claim.sub`를 건다. `auth.uid()`의 옛 정의와 새 정의 모두 회원 id를 읽는다. 지금 앱이 쓰는 RLS가 그대로 적용된다. RLS에만 기대지 않고 쿼리에도 회원 조건을 넣는다(3장).
- **바꾸지 않는 것**: Supabase의 스키마, RLS, 역할, Edge Functions, 인증 설정.
- **기본으로 꺼 둔다**: `KIDS_SUPABASE_ENABLED` 기본값 off. 꺼져 있으면 `/api/v1/kids/*`(구 `/api/kids/*`)는 Supabase에 연결하지 않고 503 `upstream_unavailable`(`supabase`)을 돌려준다. 키즈 앱은 #50 전까지 새 API를 부르지 않으므로 앱의 트래픽은 지금 경로 그대로다.
- **확인**: 실서버 읽기·쓰기 확인은 팀 테스트 계정과 그 계정의 테스트 자녀로만 한다. 순서: `SUPABASE_DATABASE_URL` 등록 → `KIDS_SUPABASE_ENABLED=true` → 테스트 계정 토큰으로 `GET /api/v1/kids/children` → 테스트 자녀 별명 `PATCH` 후 키즈 앱에서 바뀐 값 확인 → 되돌린다. 문제가 있으면 `false`로 되돌린다(배포 없이 설정값만).
- **테스트**: `tests/postgres/test_kids_supabase.py`가 Supabase와 같은 `authenticated` 역할·`auth.uid()`·RLS를 만들어 남의 자녀를 읽거나 바꾸지 못함을 확인한다.
- **#48의 키즈 API**: `GET /api/v1/kids/children`, `PATCH /api/v1/kids/children/{child_id}`(이름·별명, 앞뒤 공백 제거 후 1~30자, 하나 이상). 남의 자녀는 404 `not_found`.
- **#50 키즈 API는 Cloud SQL에만 만든다**: 키즈 앱은 RN 2.0.0 출시 때 Firebase·Cloud SQL로 한 번에 바뀌므로(#50 결정 2026-12-15) 자녀 추가·삭제, 독서 기록·목표, 찜, 서평은 Supabase 경로를 만들지 않는다. 설정 `KIDS_CLOUDSQL_ENABLED`(기본 꺼짐)가 키즈 API 전체의 저장소를 정한다.
  - 꺼짐(지금 운영): 새 API는 DB에 연결하지 않고 503 `upstream_unavailable`. 자녀 조회·수정은 위처럼 Supabase(수정은 이름·별명만, 그 밖의 필드는 503)
  - 켜짐: 자녀 조회·수정까지 모두 Cloud SQL `kids` 스키마와 `api_kids` 역할(`app/modules/kids/store.py`). 자녀 추가는 Cloud SQL, 조회는 Supabase처럼 저장소가 어긋나는 상태가 생기지 않는다
  - 켜는 때: #52 운영 이관을 적용하고 키즈 앱 2.0.0을 내보낼 때. 그 뒤 Supabase 경로(`supabase.py`, `children/repository.py`)를 지운다

## 6. 탈퇴

| 단계 | 동작 |
|---|---|
| 요청 `DELETE /api/v1/me` | **Firebase 토큰만** 받는다. 재인증 확인(토큰 `auth_time`이 5분 이내, 넘으면 401 `reauth_required`), `users.deleted_at` 기록. Apple로 로그인한 적 있는 회원(토큰의 `firebase.identities`에 `apple.com`)은 앱이 탈퇴 직전 다시 받은 `authorizationCode`와 그 앱(`app`)을 함께 보내고, 서버가 앱에 맞는 client_id(`APPLE_CLIENT_IDS`)로 바로 교환·해지한다(리프레시 토큰을 저장하지 않음, `app/integrations/apple/`). 키즈 Android는 Apple 웹 로그인으로 code를 받으므로 `app`이 `web`이고, 교환할 때 `APPLE_REDIRECT_URI`도 보낸다. code가 없거나 Apple이 거절하면 400, 설정이 비었거나 Apple 장애면 503이고 **둘 다 탈퇴를 기록하지 않는다** |
| 유예 7일 | `POST /api/v1/me/restore`만 허용하고 다른 API는 403 `account_deleted`. 복구하면 `deleted_at`을 지운다. Apple 회원은 다시 로그인하면 다시 연결된다 |
| 삭제 작업(매일, `jobs/delete_accounts.py`) | 7일 지난 회원을 **한 명씩 따로 트랜잭션으로** `users` 행 삭제(연쇄 삭제, `08-shared-db.md` 2장). 같은 트랜잭션에서 남은 외부 계정 삭제를 목록(`account_deletion_tasks`, 대상과 계정 id만)에 넣고, 커밋한 뒤 목록 전체를 처리한다(Firebase 계정 삭제, 이관 회원은 Supabase 계정 삭제. 아직 Firebase로 로그인하지 않아 `firebase_uid`가 없는 이관 회원도 #53으로 가져온 uid = id 계정을 지운다). 성공하면 완료 시각을 남기고 하루 뒤 목록에서 뺀다(이미 발급된 토큰이 최대 1시간 유효해서, 그동안 그 토큰으로 회원이 새로 생기지 않게). 실패하면 시도 횟수·오류 종류를 남겨 다음 날 다시 시도한다. 하나라도 실패하면 작업이 종료 코드 1로 끝나 알림이 된다. 목록에 남은 계정의 토큰은 회원을 새로 만들지 않고 403 `account_deleted` |
| 전환기 Supabase 토큰 | `DELETE /api/v1/me`는 403 `firebase_login_required`. Supabase 토큰에는 `auth_time`이 없어 같은 재인증 기준을 적용할 수 없고, 키즈 앱은 #53까지 기존 `delete-account`를 그대로 쓴다 |
| 전환기 삭제(#52 전) | Firebase로 탈퇴한 회원의 키즈 데이터가 아직 Supabase에 있으면(#53이 #52보다 먼저 끝난 이관 회원) 삭제 작업이 Supabase Auth Admin API로 `auth.users`도 지운다. 기존 `delete-account`가 마지막에 부르는 것과 같은 API다. `SUPABASE_SERVICE_ROLE_KEY`가 없으면 목록에 남기고 실패로 알린다. `delete-account`는 Auth 계정을 지우기 전에 키즈 테이블 행을 직접 지우므로, 외래 키가 연쇄 삭제가 아닌 테이블이 있으면 Admin API가 실패한다(목록에 남아 알림). 켜기 전에 팀 테스트 계정으로 확인한다 |

- 커뮤니티 이미지는 공개 접근을 막은 버킷(`07-operations.md` "키즈 커뮤니티 이미지 버킷")에 두고 서버가 글을 볼 수 있는 회원에게만 전달한다. 탈퇴로 글이 지워지면 이미지는 더 전달되지 않지만 버킷 객체는 남는다. 객체 정리 작업은 출시 뒤 정한다(#50 7번). 기존 Storage 파일은 테스트 데이터라 옮기지 않는다(#52).
- 삭제 작업은 삭제 전용 DB 역할 `api_purge`로 돈다(`users` 조회·삭제와 목록 관리만, 회원 데이터는 읽지 못함. 마이그레이션 `0006`).

## 7. 로그인 사용자 호출 제한

```python
# app/core/ratelimit.py
def user_rate_limit(name: str, max_calls: int, period: float) -> Callable[..., Awaitable[None]]

@router.post("/api/v1/librarian/messages", dependencies=[Depends(user_rate_limit("librarian", 30, 86400))])
```

- 회원 id 기준으로 센다. 한도를 넘으면 429 `rate_limited`(`reason`은 `daily` 또는 `minute`)와 `Retry-After`. 한도를 넘은 요청은 세지 않는다.
- `period`가 하루(86400초)면 한국 시간 자정에 초기화하고 `reason`은 `daily`(비로그인 추천과 같은 기준). 그보다 짧으면(1분, 10분) 슬라이딩 윈도우이고 `reason`은 `minute`(잠시 후 다시).
- 같은 `name`은 한 카운터를 나눠 쓴다. 로그인 확인은 `CurrentUser`와 같은 의존성이라 요청마다 한 번만 한다(탈퇴 유예 중이면 403이 먼저).
- 값(PM 기준서 §4-4): AI 사서 하루 30회, 문해력 진단 10분에 시작 20회·제출 10회·확인 120회.
- 지금은 프로세스 메모리에서 센다(인스턴스 1개). 여러 인스턴스에서 함께 세는 것은 #54.

## 8. 운영 준비물

GCP 권한이 필요한 작업이다. 코드 PR과 함께 체크리스트로 진행한다.

- Cloud SQL 사용자 분리: 마이그레이션 역할(테이블 주인), 앱 로그인 역할(자기 권한 없이 `api_core`·`api_kids`·`api_kids_admin`·`api_purge` 멤버). 삭제 작업은 같은 로그인으로 트랜잭션마다 `api_purge`를 건다
- 탈퇴 삭제 작업: Cloud Run 작업 `bookok-api-delete-accounts`(`python -m jobs.delete_accounts`)와 매일 스케줄. 작업의 서비스 계정에 Firebase Authentication Admin(`roles/firebaseauth.admin`) 권한. Firebase 계정 삭제는 메타데이터 서버 토큰으로 Identity Toolkit REST를 부른다
- Secret Manager: `SUPABASE_DATABASE_URL`, Supabase JWT 비밀키(HS256, `SUPABASE_JWT_SECRET`), Apple 로그인 키(`.p8`), 전환기 Supabase 계정 삭제용 `SUPABASE_SERVICE_ROLE_KEY`(#52까지)
- 웹 카카오 로그인(#119): API 서비스 계정에 프로젝트의 `roles/firebaseauth.admin`과 자기 자신에 대한 `roles/iam.serviceAccountTokenCreator`, 설정 `KAKAO_REST_API_KEY`·`KAKAO_REDIRECT_URIS`, 카카오 콘솔에서 클라이언트 시크릿을 켰으면 `KAKAO_CLIENT_SECRET`(Secret Manager). 비어 있으면 503으로 꺼져 있다
- 설정값: `FIREBASE_PROJECT_ID`(`bookok-491905`), `SUPABASE_URL`, `SUPABASE_JWT_SECRET`(Secret Manager)은 PR 2, `DB_ROLE_SWITCH`는 PR 3, `KIDS_SUPABASE_ENABLED`, `SUPABASE_DATABASE_URL`(Secret Manager), `APP_CHECK_MODE_KIDS`, `FIREBASE_PROJECT_NUMBER`, `APP_CHECK_APP_IDS`는 PR 4, `KIDS_CLOUDSQL_ENABLED`는 #50, `APPLE_TEAM_ID`, `APPLE_KEY_ID`, `APPLE_PRIVATE_KEY`(Secret Manager), `APPLE_CLIENT_IDS`는 PR 5a, `SUPABASE_SERVICE_ROLE_KEY`(Secret Manager)는 PR 5b에서 추가. 모두 꺼진 기본값이라 넣지 않아도 지금 동작 그대로다

### DB 역할 전환 켜는 순서

배포된 서버에 영향이 없도록 단계마다 되돌릴 수 있게 나눈다. 1은 언제 해도 동작이 바뀌지 않고, 실제로 바뀌는 것은 3뿐이다.

1. **마이그레이션 `0005`·`0006`(키즈 관리자는 `0014`까지) 적용**(`bookok-api-migrate`). 역할(`api_core`·`api_kids`·`api_kids_admin`·`api_purge`, 접속 불가), 권한, RLS가 생긴다. 지금 서버는 테이블 주인으로 접속하고 `DB_ROLE_SWITCH`가 꺼져 있어 그대로 동작한다.
2. **앱 로그인 사용자 만들기**. `gcloud sql users create`로 만든 사용자는 `cloudsqlsuperuser` 멤버가 되므로, 테이블 주인 사용자로 SQL을 실행해 만든다.
   ```sql
   CREATE ROLE bookok_api LOGIN NOINHERIT PASSWORD '<Secret Manager에 둘 값>';
   GRANT api_core, api_kids, api_kids_admin, api_purge TO bookok_api;
   GRANT CONNECT ON DATABASE <DB 이름> TO bookok_api;
   ```
   이미 만든 사용자에게는 `0014` 적용 뒤 `GRANT api_kids_admin TO bookok_api;`만 더한다(역할 전환 전에는 쓰지 않는다).
   만들기만 해서는 아무 것도 바뀌지 않는다. 이름이 `bookok_app`이 아닌 것은 그 이름이 이미 테이블 주인(마이그레이션·지금 서버 접속)이라서다(`10-prod-db.md`).
3. **서비스 전환**(한 번에, 같은 리비전으로):
   - 서비스의 `DATABASE_URL`을 `bookok_api` 접속으로 바꾼다. 마이그레이션 작업(`bookok-api-migrate`)은 계속 주인 접속을 쓰므로 시크릿을 나눈다(예: 서비스용 `DATABASE_URL_APP`, 작업용 기존 `DATABASE_URL`).
   - `DB_ROLE_SWITCH=true`.
   - 90일 삭제 작업(`bookok-api-purge`)과 탈퇴 삭제 작업(`bookok-api-delete-accounts`)도 같은 두 값을 쓴다(90일 삭제는 `api_core`, 탈퇴 삭제는 `api_purge`).
   - 배포 직후 추천 한 번, `/health`, 로그의 권한 오류(SQLSTATE 42501)를 확인한다.
4. **되돌리기**: 문제가 있으면 이전 리비전으로 트래픽을 돌린다(`07-operations.md`). DB는 1·2에서 더하기만 했으므로 되돌릴 것이 없다.

## 9. 작업 순서 (#48)

| PR | 내용 |
|---|---|
| 1 | 문서: 공용 백엔드 정의, 이 문서, 단계별 API 목록(`03-api-spec.md`) |
| 2 | 인증·회원: 토큰 검증 두 종류, 마이그레이션 `0004`(공통 테이블), `CurrentUser`, `GET`·`PATCH /api/v1/me`(구 `/api/me`), 약관 동의 API |
| 3 | DB 역할·RLS: `0005`(`kids` 스키마와 `kids.children`, 역할, 권한, RLS), 트랜잭션 헬퍼(`DB_ROLE_SWITCH`, 기본 꺼짐), CI Postgres |
| 3b | 나머지 키즈 테이블(독서 기록, 목표, 문해력, 커뮤니티, 법정대리인 동의). #52 이관 준비와 함께 Supabase 백업 스키마 기준으로 만든다. `0009`(권한·RLS 포함), `0010`(커뮤니티 구조만) |
| 4 | 키즈 API: Supabase 연결(전환기), `/api/v1/kids/children`(구 `/api/kids/children`), App Check 0단계 |
| 5a | 탈퇴 요청·복구(`DELETE /api/v1/me`, `POST /api/v1/me/restore`), Apple 토큰 해지 |
| 5b | 매일 도는 탈퇴 삭제 작업, 외부 계정 삭제(Firebase, 이관 회원의 Supabase) 재시도 목록, 삭제 전용 DB 역할 |
| 5c | 로그인 회원 기준 호출 제한 `user_rate_limit` |

- 마이그레이션 순서: `0004` 공통 → `0005` `kids`와 역할 → `0006` 탈퇴 삭제 목록과 `api_purge`(PR 5b). 성인 기록(#56)은 그때 main의 최신 head 다음 번호를 쓴다. `0003`은 추천의 `llm_rerank`(#57)가 먼저 썼다.
