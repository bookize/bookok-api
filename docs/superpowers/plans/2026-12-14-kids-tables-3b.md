# 3b 나머지 키즈 테이블 마이그레이션 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** #52 이관 리허설 전에 Cloud SQL `kids` 스키마에 옮겨 받을 나머지 키즈 테이블과 `api_kids` 권한·본인 데이터 RLS를 만든다(더하기만).

**Architecture:** Alembic `0009`(독서 기록·목표·문해력 5개·법정대리인 동의, 권한, RLS)와 `0010`(커뮤니티 4개, 구조만, 권한 없음) 두 개. 0005·0007 방식 그대로(`APP_USER`·`OWN_BOOK` 식을 파일 안에 고정, FORCE 안 함). 앱 코드는 바꾸지 않는다. ORM 모델은 키즈 API를 옮길 때(#50) 만든다(모델·마이그레이션 일치 검사가 없어 지금 필요 없음).

**Tech Stack:** Alembic, SQLAlchemy, PostgreSQL 16, pytest `@pytest.mark.postgres`(`TEST_DATABASE_URL`)

**Spec:** `docs/08-shared-db.md`(1장 ERD, 2장 이관 규칙·탈퇴와 삭제, 3장 권한·RLS), `docs/09-shared-backend.md` 9장 PR 3b 행, #52 이관 판정 표. 원본 컬럼: 키즈 `supabase/migrations`(문해력), #46 진행 기록 2(마이그레이션에 없는 11개 테이블).

## Global Constraints

- 브랜치 `feat/52-kids-tables`, 커밋 끝에 `Refs #52`. Claude 서명 없음
- 마이그레이션은 더하기만: 기존 테이블·데이터·정책 변경 없음, `FORCE ROW LEVEL SECURITY` 없음(테이블 주인인 지금 앱 로그인은 동작이 같다)
- 외래 키: `users` 참조는 모두 `ON DELETE CASCADE`, `kids.children` 참조도 `CASCADE`, `books.id` 참조는 `NO ACTION`(기본값), `literacy_item_responses.assessment_id`는 `SET NULL`
- `api_core`는 새 `kids` 테이블에 아무 권한도 없다. `public` 쪽 권한 표(08 문서 3장)는 바꾸지 않는다
- `literacy_passages.embedding`과 pgvector는 만들지 않는다(결정 4). 예스24 데이터 컬럼 없음
- `literacy_assessments.prescribed_books`(JSON 스냅샷) 대신 `prescribed_isbns text[]`
- 키즈 Supabase 쪽은 아무것도 바꾸지 않는다. 운영 DB 적용은 사용자에게 절차로 넘긴다
- 테스트·확인은 가짜 uuid만. 백업에서 꺼내는 것은 스키마(DDL)뿐, 행 데이터는 보지 않는다

## 결정이 필요한 것 (계획 확정 전에 확인)

1. **직접 입력 도서 삭제 확인(`book_in_use`)**: 메모에는 "키즈 테이블도 넣는다"였지만, `delete_manual_book`은 `api_core`로 돈다. `api_core`에 `kids.read_books` 읽기를 주면 3장의 분리가 깨진다. **추천**: 사전 확인 쿼리는 그대로 두고, 이미 있는 `IntegrityError → BookInUse` 분기(외래 키 `NO ACTION`, 검사는 테이블 주인 권한)에 맡긴다. Postgres 테스트로 409가 나는 것을 고정하고 docstring만 고친다.
2. **커뮤니티(`posts`·`comments`·`reports`·`reviews`)**: **추천**: 구조만 만들고 `api_kids` 권한·RLS는 주지 않는다(닫힌 쪽). 공개 읽기·본인 쓰기·관리자 처리 같은 규칙은 커뮤니티 API를 옮길 때(#50) 정한다.
3. **문해력 콘텐츠 권한**: `literacy_passages`·`literacy_questions`는 `api_kids`에 `SELECT`만. 지금 키즈 Edge Function이 문항을 LLM으로 생성·저장하는데, 그 흐름을 옮길 때 `INSERT`를 더한다.
4. **`kids.guardian_consents`**: 09 문서의 3b 범위라 포함한다(메모에는 빠져 있었음). 동의 증빙이라 `api_kids`에 `SELECT, INSERT`만(수정·삭제 없음). 탈퇴 시 연쇄 삭제는 쟁점 B-4가 정해질 때까지 현재 설계 그대로.

## Review Focus

1. 다른 회원의 `child_id`를 넣는 쓰기: 외래 키 검사는 RLS를 안 거치므로 `kids.children`만 RLS가 있어도 막히지 않는다. `read_books`·`reading_goals`·`literacy_assessments`·`guardian_consents`의 `WITH CHECK`에 자녀 소유 검사(`OWN_CHILD`)가 있어야 한다 → Task 2 테스트
2. 다른 회원의 직접 입력 도서를 `kids.read_books`가 참조 → `OWN_BOOK` 검사로 거부, `book_id` NULL(직접 입력 챌린지)은 통과 → Task 2 테스트
3. 탈퇴 삭제 한 번에 키즈 기록·직접 입력 도서가 함께 지워질 때 `NO ACTION`이 오류 없이 끝나는지 → Task 3 테스트
4. 진단 삭제 뒤 문항 응답 통계가 `assessment_id` NULL로 남는지 → Task 2 테스트
5. `downgrade`가 0008 상태로 깨끗이 돌아가는지(역할은 지우지 않음) → Task 4 확인 단계

---

### Task 1: 원본 스키마 확정 (DDL만 추출)

#46 기록에는 컬럼 이름·타입만 있고 NOT NULL·기본값·CHECK가 없다. 대시보드로 만든 테이블(`read_books`, `reading_goals`, `posts`, `comments`, `reports`, `reviews`)은 이 값이 백업 덤프에만 있다.

**Files:**
- Create: 스크래치패드의 `kids-schema.sql`(저장소에 넣지 않음)

- [ ] **Step 1: 사용자에게 스키마 추출 절차를 넘긴다**(Secret Manager 비밀번호가 필요하므로 사용자가 실행)

```bash
# 복호화한 덤프에서 스키마만, 6개 테이블만. 행 데이터는 꺼내지 않는다
pg_restore --schema-only --no-owner --no-privileges \
  -t read_books -t reading_goals -t posts -t comments -t reports -t reviews \
  -f kids-schema.sql kids.dump
```

- [ ] **Step 2: 컬럼별 NOT NULL·기본값·CHECK를 아래 Task 2·4의 표와 대조한다.** 원본이 NOT NULL이면 따르고, 원본에 없는 제약은 더하지 않는다(이관 리허설에서 원본 행이 들어가야 한다). 차이는 이 계획 문서에 적는다.

---

### Task 2: `0009` 독서 기록·목표·문해력·법정대리인 동의

**Files:**
- Create: `migrations/versions/0009_kids_records_literacy.py`
- Create: `tests/postgres/test_kids_tables.py`

**Interfaces:**
- Consumes: 0005의 `kids` 스키마, `kids.children`, 역할 `api_core`·`api_kids`; `tests/postgres/test_roles_rls.py`의 헬퍼 패턴(`owner_exec`, `app_exec`, `assert_denied`, `members` 픽스처). 헬퍼는 새 파일에 복사하지 말고 `test_roles_rls.py`에서 import한다
- Produces: revision `"0009"`(down `"0008"`), 아래 테이블

**테이블 (`schema="kids"`)** — 원본 그대로, 아래 변경만. NOT NULL은 Task 1 결과로 확정

| 테이블 | 컬럼 | 원본과 다른 점 |
|---|---|---|
| `read_books` | `id uuid PK default gen_random_uuid()`, `user_id uuid NOT NULL`→users, `child_id bigint`→children, `book_id uuid`→books, `read_date timestamptz`, `created_at timestamptz default now()`, `observation_data jsonb`, `rating int`, `difficulty_rating text`, `reading_time_minutes int` | `book_id` bigint→uuid. 인덱스 `user_id`, `child_id`, `book_id` |
| `reading_goals` | `id uuid PK`, `user_id`→users, `child_id`→children, `goal_type text`, `target_books int`, `start_date date`, `end_date date`, `is_active bool`, `created_at`, `updated_at` | 인덱스 `user_id`, `child_id` |
| `literacy_passages` | 원본 컬럼(`title`…`key_vocabularies`, `is_active`, `created_at`), `source_attribution` 기본값 `'Book,ok 자체 제작 지문'` | `embedding`과 hnsw 인덱스 없음. 부분 인덱스 `(grade_level, genre) WHERE is_active` 유지 |
| `literacy_questions` | 최종 원본: `passage_id` NULL 가능, `evidence` NULL 가능, `question_type text NOT NULL default 'passage'`, `grade_level smallint`, `item_order smallint NOT NULL default 0`, `review_note text` | CHECK `options_len`, `item_order_range`, `type_shape`와 유일 인덱스 `(passage_id, area, item_order)`·`(grade_level, question_type, md5(question)) WHERE passage_id IS NULL`, 인덱스 그대로 |
| `literacy_assessments` | 최종 원본 컬럼(`scoring_version`, `passage_snapshot`, `session_nonce`, `score_fluency` NULL 가능 포함) | `prescribed_books` 대신 `prescribed_isbns text[] default '{}'`. `passage_id`→passages `RESTRICT`. `score_range` CHECK는 `NOT VALID` 없이(빈 테이블). 유일 `session_nonce WHERE NOT NULL`, 인덱스 `(child_id, created_at DESC)`, `user_id`, `passage_id` |
| `literacy_item_responses` | 원본 그대로(`bigint identity always`, `UNIQUE (session_nonce, question_id)`) | 이관이 0행이라 `ALWAYS` 유지 |
| `literacy_word_answers` | 원본 그대로, PK `(nonce, question_id)` | |
| `guardian_consents` | `id bigint identity PK`, `child_id bigint NOT NULL`→children, `user_id uuid NOT NULL`→users, `version text NOT NULL`, `agreed_at timestamptz NOT NULL default now()` | 신규. 인덱스 `child_id`, `user_id` |

우선 확인할 원본 인덱스 이름: 0005처럼 `op.f()` 명명 규칙을 쓰고 원본 이름은 따르지 않는다.

**권한(`api_kids`만)**

| 테이블 | 권한 | RLS 정책 |
|---|---|---|
| `read_books` | SELECT, INSERT, UPDATE, DELETE | `own_rows`: `USING (user_id = APP_USER) WITH CHECK (user_id = APP_USER AND OWN_CHILD AND OWN_BOOK)` |
| `reading_goals` | SELECT, INSERT, UPDATE, DELETE | `own_rows`: 같은 식에서 `OWN_BOOK` 뺌 |
| `literacy_assessments` | SELECT, INSERT, DELETE | `own_rows`: `user_id` + `OWN_CHILD` |
| `guardian_consents` | SELECT, INSERT | `own_rows`: `user_id` + `OWN_CHILD` |
| `literacy_passages`, `literacy_questions` | SELECT | 없음(콘텐츠) |
| `literacy_item_responses` | SELECT, INSERT | 없음(회원 식별자 없음) |
| `literacy_word_answers` | SELECT, INSERT, DELETE | 없음 |

```python
# 0009 안에 고정하는 새 식. child_id가 없는 기록(부모 본인 기록)은 통과한다
OWN_CHILD = (
    "(child_id IS NULL OR EXISTS (SELECT 1 FROM kids.children c"
    " WHERE c.id = child_id AND c.parent_id = user_id))"
)
```

`literacy_item_responses`의 identity는 `GENERATED ALWAYS`라 시퀀스 권한이 필요 없다(0005 주석과 같음). `downgrade`는 테이블만 지운다(권한·정책은 함께 사라짐, 역할은 그대로).

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/postgres/test_kids_tables.py`, `pytestmark`는 `test_roles_rls.py`와 같게)

```python
KIDS_TABLES = ("read_books", "reading_goals", "literacy_passages", "literacy_questions",
               "literacy_assessments", "literacy_item_responses", "literacy_word_answers",
               "guardian_consents")

@pytest.mark.parametrize("table", KIDS_TABLES)
def test_core_role_cannot_read_new_kids_tables(members, table):
    assert_denied(f"SELECT 1 FROM kids.{table}", "api_core", members[0])

def test_read_books_visible_only_to_owner(members): ...
    # 주인이 a·b 기록을 하나씩 넣고, api_kids + a로 조회하면 a의 1행만

def test_read_books_rejects_other_members_child(members): ...
    # a로 b의 child_id를 넣으면 42501

def test_read_books_rejects_other_members_manual_book_but_allows_null_book(members): ...
    # b의 직접 입력 도서 → 42501, book_id NULL → 성공, ISBN 도서 → 성공

def test_reading_goals_and_assessments_reject_other_members_child(members): ...
    # reading_goals, literacy_assessments 각각 b의 child_id → 42501

def test_guardian_consents_cannot_be_updated_or_deleted(members): ...
    # INSERT 성공, UPDATE·DELETE → 42501

def test_literacy_content_is_read_only_for_kids_role(members): ...
    # passages SELECT 성공, INSERT → 42501

def test_item_responses_survive_assessment_deletion(members, owner_engine): ...
    # 진단 1건 + 응답 1건, 진단 삭제 후 응답 assessment_id IS NULL, 행 수 1
```

`members` 픽스처의 자녀 id·도서 id가 필요하면 `test_roles_rls.py`의 픽스처가 넣는 값을 주인 접속으로 조회해서 쓴다(픽스처를 바꾸지 않는다).

- [ ] **Step 2: 실패 확인**

Run: `TEST_DATABASE_URL=postgresql://postgres:postgres@localhost/postgres uv run pytest tests/postgres/test_kids_tables.py -v`
Expected: FAIL (`relation "kids.read_books" does not exist` 등)

- [ ] **Step 3: `0009` 작성** — 위 표대로. 모듈 docstring에 "더하기만, FORCE 안 함, 커뮤니티는 0010, embedding 제외 이유(결정 4)"를 0005·0007 말투로

- [ ] **Step 4: 통과 확인** — Step 2와 같은 명령, Expected: PASS

- [ ] **Step 5: 커밋**

```bash
git add migrations/versions/0009_kids_records_literacy.py tests/postgres/test_kids_tables.py
git commit -m "feat(db): 키즈 독서 기록·목표·문해력·법정대리인 동의 테이블과 권한·RLS (0009)

Refs #52"
```

---

### Task 3: 탈퇴 연쇄 삭제와 직접 입력 도서 삭제 확인

**Files:**
- Modify: `tests/postgres/test_account_deletion.py`(`seed_member`, `MEMBER_ROWS`, 기대값)
- Modify: `tests/postgres/test_manual_books_service.py`
- Modify: `app/features/records/repository.py:163`(docstring만, 결정 1을 따를 때)

**Interfaces:**
- Consumes: Task 2의 테이블

- [ ] **Step 1: 테스트 수정**
  - `seed_member`가 `kids.read_books`(자녀 + 그 회원의 직접 입력 도서), `kids.reading_goals`, `kids.literacy_assessments`(지문 1개를 주인이 만들어 씀), `kids.guardian_consents`를 1행씩 넣는다
  - `MEMBER_ROWS`에 `"kids records"`, `"kids goals"`, `"assessments"`, `"guardian consents"` 추가, 남는 회원 기대값은 각 1
  - `test_manual_books_service.py`에 `test_delete_manual_book_used_by_kids_record_raises_book_in_use`: 주인 접속으로 그 도서를 쓰는 `kids.read_books` 행을 넣고, `delete_manual_book`이 `BookInUse`를 던지며 도서가 남는다

- [ ] **Step 2: 실행** — `uv run pytest tests/postgres/test_account_deletion.py tests/postgres/test_manual_books_service.py -v` (TEST_DATABASE_URL 포함). 연쇄 삭제 테스트는 Task 2 후라 바로 PASS가 정상이다(외래 키가 이미 CASCADE·NO ACTION). FAIL이면 0009의 외래 키를 고친다

- [ ] **Step 3: `manual_book_in_use` docstring에 "키즈 기록은 `api_core`가 읽지 못해 확인하지 않고, 외래 키(`NO ACTION`) 위반을 `BookInUse`로 바꾼다"를 적는다**

- [ ] **Step 4: 커밋** (`test: 탈퇴 연쇄 삭제·직접 입력 도서 삭제에 키즈 테이블 포함`, `Refs #52`)

---

### Task 4: `0010` 커뮤니티 구조

**Files:**
- Create: `migrations/versions/0010_kids_community.py`
- Modify: `tests/postgres/test_kids_tables.py`

| 테이블 | 컬럼(#46 기록, NOT NULL은 Task 1) | 외래 키 |
|---|---|---|
| `posts` | `id bigint identity PK`, `created_at`, `title`, `content`, `category`, `author_nickname`, `views int`, `image_url`, `is_notice bool`, `is_deleted bool`, `likes int`, `user_id uuid` | `user_id`→users CASCADE |
| `comments` | `id bigint identity PK`, `post_id`, `author_id`, `author_nickname`, `content`, `parent_id`, `is_secret`, `created_at`, `is_deleted` | `post_id`→posts CASCADE, `author_id`→users CASCADE, `parent_id`→comments CASCADE |
| `reports` | `id uuid PK default gen_random_uuid()`, `user_id`, `type`, `title`, `content`, `target_type`, `target_id text`, `status`, `reply_content`, `created_at`, `updated_at` | `user_id`→users CASCADE |
| `reviews` | `id uuid PK`, `book_id uuid`, `user_id`, `rating int`, `review_text`, `created_at` | `book_id`→books NO ACTION, `user_id`→users CASCADE |

외래 키 컬럼마다 인덱스. 권한·RLS 없음(결정 2). docstring에 "권한·RLS는 커뮤니티 API를 옮길 때, `reviews`는 그때 `OWN_BOOK`도"를 적는다.

- [ ] **Step 1: 테스트 추가** — `test_community_tables_closed_until_api`: 4개 테이블 각각 `api_kids`·`api_core`로 SELECT → 42501
- [ ] **Step 2: 실패 확인**(관계 없음)
- [ ] **Step 3: `0010` 작성**(revision `"0010"`, down `"0009"`)
- [ ] **Step 4: 통과 확인 + 되돌리기 확인**: 로컬 임시 DB에서 `uv run alembic upgrade head && uv run alembic downgrade 0008 && uv run alembic upgrade head`가 오류 없이 끝난다(`DATABASE_URL`을 반드시 로컬로)
- [ ] **Step 5: 커밋** (`feat(db): 키즈 커뮤니티 테이블 구조 (0010)`, `Refs #52`)

---

### Task 5: 문서와 전체 확인

**Files:**
- Modify: `docs/08-shared-db.md` — ERD에 `kids_literacy_*`·`kids_read_books`의 바뀐 타입(`book_id uuid`) 확인, 4장 C-4 순서에 `0009`·`0010` 추가, 3장 RLS 목록에 `OWN_CHILD` 검사 한 줄
- Modify: `docs/09-shared-backend.md` — 3장 RLS 테이블 목록(115행 근처), 9장 3b 행에 마이그레이션 번호
- Modify: `app/features/kids/models.py` docstring의 "나머지 키즈 테이블은 #52 이관 준비와 함께 추가한다" → "마이그레이션 0009·0010에 있고 모델은 API를 옮길 때 만든다"

- [ ] **Step 1: 문서 수정**
- [ ] **Step 2: 전체 확인**

```bash
uv run ruff check . && uv run ruff format --check . && uv run ty check
TEST_DATABASE_URL=... uv run pytest
```
Expected: 모두 통과. API 스키마를 바꾸지 않았으므로 `openapi.json` 변화 없음(테스트가 확인)

- [ ] **Step 3: 커밋** (`docs: 키즈 테이블 마이그레이션 0009·0010 반영`, `Refs #52`)
- [ ] **Step 4: PR 본문에 운영 적용 절차**: 운영 DB 적용은 사용자가 한다. 적용 전 `alembic current`가 `0008`인지 확인 → `alembic upgrade head` → 개인 조회 계정으로 `kids` 테이블 목록·행 수 0 확인. 키즈 앱·현재 서버 동작에는 영향 없음(새 테이블만, 앱 코드 변경 없음). #51 새 인스턴스를 먼저 만들면 거기에 적용한다
