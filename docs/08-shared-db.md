# 공유 DB 설계 (계정·아동 정보·스키마 통합)

웹, 키즈 앱, 성인 앱이 함께 쓰는 Cloud SQL(PostgreSQL 16)의 데이터 구조다(#47). **초안이며, 4장의 "남은 쟁점"을 합의한 뒤 Alembic 마이그레이션을 쓴다.**

## 전제(확정)

| 항목 | 내용 | 근거 |
|---|---|---|
| 백엔드·DB·인증 | `bookok-api` 하나, Cloud SQL 하나, Firebase Auth | #45, #48, #53 |
| 계정 | 키즈 앱과 성인 앱은 같은 계정이다. 자녀는 계정이 아니라 부모 계정 아래의 데이터다 | #47 |
| 키즈 데이터 격리 | 성인 앱은 키즈 데이터에 접근하지 않는다. 키즈 전용 API로만 연다 | #47, PM 기준서 §1-2 |
| 가입·탈퇴 | 만 14세 이상만 가입한다. 탈퇴는 7일 유예 뒤 연관 데이터를 연쇄 삭제한다 | #47, PM 기준서 §4-2 |
| 90일 삭제 | 고민 원문과 LLM 이유만 비우고 익명 통계는 남긴다(`jobs/purge.py`) | #55 |
| 도서 데이터 | ISBN, 표준 카테고리(15개), 직접 입력 도서만 저장한다. 예스24 제목·소개·목차·표지와 임베딩 벡터는 저장하지 않는다 | PM 기준서 §4-1, `CLAUDE.md` |
| 기존 테이블 | Supabase 21개 중 15개 이관, 6개 폐기. 게시글·댓글·신고·Storage는 테스트 데이터라 데이터를 옮기지 않고 구조만 만든다 | #52 |

## 1. 통합 ERD

스키마는 둘이다. 공통·성인 테이블은 `public`(웹 추천 테이블은 웹 DB, `0012`), 키즈 전용 테이블은 `kids`(그림에서 `kids_` 접두어)에 둔다. 외래 키는 `kids → public` 방향만 허용하고, `public`의 테이블은 `kids`를 참조하지 않는다.

```mermaid
erDiagram
    users ||--o{ user_consents : "동의 이력"
    users ||--o{ reading_records : ""
    users ||--o{ reading_goals : ""
    users ||--o{ book_scraps : ""
    users ||--o{ books : "직접 입력"
    categories ||--o{ books : ""
    books ||--o{ reading_records : ""
    books ||--o{ book_scraps : ""

    users ||--o{ kids_children : "부모"
    users ||--o{ kids_guardian_consents : ""
    kids_children ||--o{ kids_guardian_consents : ""
    kids_children ||--o{ kids_read_books : ""
    kids_children ||--o{ kids_reading_goals : ""
    kids_children ||--o{ kids_literacy_assessments : ""
    books |o--o{ kids_read_books : ""
    kids_literacy_passages ||--o{ kids_literacy_questions : ""
    kids_literacy_passages ||--o{ kids_literacy_assessments : ""
    kids_literacy_assessments |o--o{ kids_literacy_item_responses : "익명 통계"
    kids_literacy_questions ||--o{ kids_literacy_item_responses : ""
    kids_literacy_questions ||--o{ kids_literacy_word_answers : ""
    users ||--o{ kids_posts : ""
    kids_posts ||--o{ kids_comments : ""
    users ||--o{ kids_reports : ""
    users ||--o{ kids_reviews : ""


    users {
        uuid id PK "이관 회원은 Supabase auth.users.id 그대로"
        text firebase_uid UK "전환기(#53 전) null 허용"
        text nickname
        text auth_provider
        boolean is_admin
        jsonb favorite_libraries
        timestamptz created_at
        timestamptz deleted_at "탈퇴 요청 시각, 7일 뒤 삭제"
    }
    user_consents {
        bigint id PK
        uuid user_id FK
        text consent_type "terms, privacy, age14, marketing, concern_ai, kids_terms"
        text version
        text app "kids, adult, web"
        timestamptz agreed_at
        timestamptz withdrawn_at
    }
    categories {
        text code PK "15개"
        text name
        int sort_order
    }
    books {
        uuid id PK
        text isbn13 UK "직접 입력 도서는 null 가능"
        text category_code FK
        text title "직접 입력 도서만"
        text_array authors "직접 입력 도서만"
        uuid created_by FK "직접 입력 도서만"
        timestamptz created_at
    }
    reading_records {
        uuid id PK
        uuid user_id FK "user_id, book_id, read_date 유일(재독은 다른 날짜)"
        uuid book_id FK
        date read_date "KST"
        numeric rating "0.5~5.0, 0.5 단위"
        text review "2000자 이하"
        text category_override FK "책 기본 카테고리 대신 쓸 값, null 가능"
        timestamptz created_at
        timestamptz updated_at
    }
    reading_goals {
        uuid user_id PK
        int year PK
        int target_count
    }
    book_scraps {
        uuid user_id PK
        uuid book_id PK
        timestamptz created_at
    }
    kids_children {
        bigint id PK
        uuid parent_id FK
        text name
        text nickname
        date birthdate
        text gender
        text_array preferred_topics
        text age_group "영아·유아·초등저학년·초등고학년, 0011"
        timestamptz created_at
    }
    kids_guardian_consents {
        bigint id PK
        bigint child_id FK
        uuid user_id FK
        text version
        timestamptz agreed_at
    }
    kids_read_books {
        uuid id PK
        uuid user_id FK
        bigint child_id FK
        uuid book_id FK "직접 입력 챌린지는 null"
        timestamptz read_date
        int rating
        text difficulty_rating
        int reading_time_minutes
        jsonb observation_data
    }
    kids_reading_goals {
        uuid id PK
        uuid user_id FK
        bigint child_id FK
        text goal_type
        int target_books
        date start_date
        date end_date
        boolean is_active
    }
    kids_literacy_passages {
        uuid id PK
        text title
        text content
        int grade_level
        text genre
        jsonb key_vocabularies
    }
    kids_literacy_questions {
        uuid id PK
        uuid passage_id FK "낱말 문항은 null"
        text area
        text question_type
        jsonb options
        int correct_answer
    }
    kids_literacy_assessments {
        uuid id PK
        uuid user_id FK
        bigint child_id FK
        uuid passage_id FK
        int total_bli_score
        text ai_diagnosis_summary
        text_array prescribed_isbns "기존 prescribed_books에서 ISBN만"
        jsonb passage_snapshot
    }
    kids_literacy_item_responses {
        bigint id PK
        uuid assessment_id FK "삭제 시 null"
        uuid question_id FK
        boolean is_correct
    }
    kids_literacy_word_answers {
        uuid nonce PK
        uuid question_id PK
        smallint selected
    }
    kids_posts {
        bigint id PK
        uuid user_id FK
        text title
        text content
    }
    kids_comments {
        bigint id PK
        bigint post_id FK
        uuid author_id FK
        text content
    }
    kids_reports {
        uuid id PK
        uuid user_id FK
        text target_type
        text target_id
    }
    kids_reviews {
        uuid id PK
        uuid user_id FK
        uuid book_id FK
        int rating
        text review_text
    }
```

그림에는 관계를 읽는 데 필요한 컬럼만 넣었다. 문해력 테이블의 나머지 컬럼(점수, 채점 버전 등)은 키즈 마이그레이션 그대로다.

### 테이블별 출처

| 스키마 | 테이블 | 출처 | 원래 테이블 | 비고 |
|---|---|---|---|---|
| public | `users` | 성인 + 키즈 | 성인 `users`, 키즈 `auth.users` + `profiles` | 회원 하나로 통합 |
| public | `user_consents` | 신규 | 키즈 `profiles.eula_agreed_at` | #47 약관 추천안의 동의 이력 |
| public | `categories` | 성인 | `categories` | 표준 카테고리 15개 |
| public | `books` | 성인 + 키즈 | 성인 `books`, 키즈 `books` | 최소 도서 마스터. 외부 도서 정보 컬럼 제거 |
| public | `reading_records` | 성인 | `reading_records` | 3단계(#56)에서 데이터 이전 |
| public | `reading_goals` | 성인 | `reading_goals` | 성인 연간 목표 |
| public | `book_scraps` | 키즈 | `book_scraps` | 자녀가 아니라 회원 데이터라 공통에 둔다(쟁점 A-3) |
| (웹 DB) | `recommendation_*` 4개 | 추천 | `migrations/0001`, `0002` | #94부터 웹 DB(Neon, `migrations_web`)에만 둔다. 코어 DB의 테이블은 `0012`에서 지웠다(2026-12-21, 전환 전 확인용 기록 5건은 옮기지 않음) |
| kids | `children` | 키즈 | `children` | 필수 이관 |
| kids | `guardian_consents` | 신규 | 없음 | 자녀 추가 시 법정대리인 동의 |
| kids | `read_books` | 키즈 | `read_books` | 키즈 앱의 자녀 독서 기록(`child_id` 필수, 원본과 같음). 성인 기록과 합치지 않는다(결정 1) |
| kids | `reading_goals` | 키즈 | `reading_goals` | 성인 `reading_goals`와 구조가 달라 따로 둔다 |
| kids | `literacy_passages`, `literacy_questions` | 키즈 | 같은 이름 | 필수 이관. `embedding`은 옮기지 않는다(결정 4) |
| kids | `literacy_assessments`, `literacy_item_responses`, `literacy_word_answers` | 키즈 | 같은 이름 | 필수 이관 |
| kids | `posts`, `comments`, `reports`, `reviews` | 키즈 | 같은 이름 | 구조만 만든다(데이터 없음). 권한·RLS는 `0011`(서평)·`0013`(커뮤니티) |
| kids | `post_likes`, `post_views`, `user_blocks` | 신규 | 옛 `posts.likes`·`views` 숫자, 기기 저장소의 차단 목록 | 회원당 한 번 좋아요·조회, 서버에 저장하는 차단(#50 7번, `0013`) |
| kids | `popups` | 키즈 | `popups` | #52에서 폐기했다가 앱 첫 화면 팝업·관리자 팝업 때문에 다시 만든다(데이터는 옮기지 않음, `0013`) |
| 폐기 | | 키즈 | `app_sessions`, `service_usage_logs`, `literacy_session_nonces`, `literacy_rate_events`, `deep_report_requests` | #52 판정(`popups`는 `0013`에서 다시 만듦). 호출 제한·세션은 `bookok-api` 방식으로 대체(#54) |

## 2. 키즈 Supabase → 새 스키마 이관 규칙

### 공통 규칙

- **회원 참조**: 키즈 테이블의 `user_id`, `parent_id`, `author_id`는 모두 `auth.users.id`(uuid)다. 이관 회원의 `users.id`를 이 값 그대로 두면 회원 참조를 다시 매핑할 필요가 없다. 새로 가입하는 회원은 `gen_random_uuid()`를 쓴다.
- **`auth.users` → `users.firebase_uid` 연결**: Firebase로 회원을 가져올 때(#53) Firebase uid를 Supabase uuid 문자열로 지정한다(결정 2). 카카오 커스텀 토큰의 uid도 같은 값을 쓴다. 그러면 이관 회원은 `firebase_uid = id::text`가 된다. Firebase 가져오기 전 전환기(#48)에는 Supabase 토큰의 `sub`로 `users.id`를 찾고 `firebase_uid`는 null로 둔다. #53이 끝나면 `firebase_uid`를 `NOT NULL`로 바꾼다.
- **도서 참조**: 키즈 `books.id`(bigint, 숫자 ISBN을 id로 쓰기도 함)는 새 `books.id`(uuid)로 바뀐다. 이관 스크립트가 `옛 id → 새 id` 대응표를 만들고 `read_books.book_id`, `book_scraps.book_id`를 바꾼다.
- **`auth.uid()` 의존 제거**: RLS의 `auth.uid()`는 `current_setting('app.user_id')`로 바꾼다(성인 `0001_init.sql` 방식). 가입 트리거(`handle_new_user*`), `ensure_book` RPC, 관리자 필드 보호 트리거는 `bookok-api` 서비스 코드가 대신한다.
- **확장**: `pgcrypto`, `uuid-ossp`는 필요 없다(`gen_random_uuid()`는 PG13부터 기본). `vector`(pgvector)도 필요 없다(결정 4).
- **검증**: 테이블별 건수와 외래 키 무결성만 비교한다. 값 검증이 필요하면 사람이 행을 보지 않도록 컬럼 해시를 비교한다.
- **실행**: 이관은 Alembic이 아닌 1회용 스크립트로 한다(#52). Alembic은 빈 스키마까지만 만든다.

### 실행

```bash
uv run python -m jobs.migrate_kids --source postgresql://.../복원한_DB        # 시험 실행(끝에 되돌림)
uv run python -m jobs.migrate_kids --source postgresql://.../복원한_DB --apply  # 커밋
```

- **원본**은 키즈 Supabase 백업을 로컬 Postgres에 복원한 DB다(`--source`). 운영 Supabase에 직접 붙지 않는다. **대상**은 `DATABASE_URL`(테이블 주인 `bookok_app`, RLS 적용 안 됨)이다. 로컬에서 실행할 때 `DATABASE_URL`이 운영 DB를 가리키지 않는지 먼저 확인한다.
- 모든 쓰기는 한 트랜잭션이다. 기본은 시험 실행이라 건수를 출력하고 되돌린다. `--apply`가 있을 때만 커밋한다. 건수가 계획과 다르거나 DB 오류가 나면 아무것도 쓰지 않고 종료 코드 1로 끝난다.
- **가드**: 대상 `kids.children`에 행이 있으면 아무것도 쓰지 않고 멈춘다. 두 번 실행하지 않는다. 다시 해야 하면 대상을 새로 만든다.
- 출력은 표 이름과 건수(옮길 건수, 들어간 건수)와 버림·건너뜀 건수뿐이다. 회원 값과 id는 출력하지 않는다. DB 오류도 메시지(값이 들어 있을 수 있음) 대신 오류 종류만 낸다.
- 대상에 같은 ISBN13 도서(성인 앱이 만든 것)가 있으면 그 도서를 쓴다. 같은 id의 `users` 행(전환기 공용 API가 만든 것)이 있으면 그 행에 합친다(`users_existing`, `09-shared-backend.md` 2장): 닉네임·`favorite_libraries`는 이관 값으로, 관리자 권한은 둘 중 하나라도 있으면 유지, 가입 시각은 더 이른 쪽, `firebase_uid`는 이미 있으면 그대로. 이관 대상이 아닌 회원의 전환기 행은 지운다: 탈퇴 상태(`users_withdrawn_deleted`), `auth.users`에 없고 `firebase_uid`가 없는 행(`users_missing_deleted`).
- 기록·목표·진단의 `user_id`가 자녀의 부모와 다르면 멈춘다(대상 RLS 규칙을 주인 접속이 거치지 않으므로).
- 공용 API에서 이미 탈퇴한 회원(대상 `account_deletion_tasks`에 원본 회원 id와 같은 `subject`가 있음, 대상 종류 무관)도 탈퇴 회원으로 본다(`users_deletion_requested`). Supabase 계정 삭제가 아직 안 됐거나 덤프를 그보다 먼저 떠서 원본에 남아 있어도 되살리지 않는다. 완료된 삭제 목록은 하루 뒤 지워지므로, 실제 이관은 쓰기를 멈춘 뒤 새로 뜬 덤프로 한다.
- 탈퇴 회원의 자녀·기록·찜·진단은 옮기지 않는다. 옮기지 않은 진단을 가리키는 문항 응답은 `assessment_id`를 비워 익명 통계로 옮긴다(`ON DELETE SET NULL`과 같다).
- 결정(2026-12-14):
  - 프로필(`profiles`) 없는 회원도 옮긴다(닉네임 null). 원본 기준 3명이다.
  - 아무도 참조하지 않는 ISBN 아닌 도서(사서 추천 10권, 4자리 `bookid`)는 버린다. 키즈 앱이 읽지 않는다(bookok-kids 40f9ecd 확인).
- 결정(2026-12-15): `bookid`가 978·979로 시작하지 않는 13자리 숫자(놀이책 등의 상품 바코드)도 ISBN 도서처럼 번호만 옮긴다(`isbn13`, 제목·저자 없음). 키즈 앱의 `ensure_book`은 예스24 검색 결과의 제목을 그대로 저장했으므로, 직접 입력 도서로 옮기면 예스24 제목이 DB에 남는다(약관). 원본 기준 1권이다. `book_id` 없는 찜의 `isbn`도 같은 규칙이다.
- 운영 적용은 키즈 앱 전환(#50·#53) 때 최신 덤프로 한다. 그 전에는 백업을 복원한 로컬 DB와 `alembic upgrade head`만 한 로컬 대상으로 시험 실행(리허설)까지만 한다.

### 테이블별 컬럼 변환

| 원래(키즈) | 새 테이블 | 변환 |
|---|---|---|
| `auth.users` | `users` | `id` 그대로, `created_at` 그대로, `auth_provider`는 가입 제공자(`google`/`apple`/`kakao`/`email`). 이메일·비밀번호 해시는 `users`에 넣지 않고 Firebase로만 옮긴다(#53) |
| `profiles` | `users` | `nickname` → `nickname`(20자 초과는 자르고 건수만 기록), `is_admin` 또는 `role = 'admin'` → `is_admin`, `favorite_libraries` → 그대로. `full_name`·`name`·`phone`·`birthdate`·`email`은 옮기지 않는다(쟁점 B-1). `is_active`·`unlinked_at`이 탈퇴 상태인 회원은 옮기지 않고, #53에서 Firebase로도 가져오지 않는다. 전환기에 공용 API가 만든 이 회원의 `users` 행은 이관 때 지운다(`09-shared-backend.md` 2장) |
| `profiles.eula_agreed_at` | `user_consents` | 커뮤니티 이용 규약(아동 안전 가이드라인) 동의 시각이다(옛 앱 커뮤니티 첫 화면). 값이 있으면 `consent_type = 'kids_community'`(#50 7번, `0013`에서 추가. 그 전 리허설은 `terms`로 옮겼다), `version = 'kids-legacy'`, `app = 'kids'`, `agreed_at = eula_agreed_at` 한 행 |
| `books` | `books` | `bookid`가 ISBN13이면 `isbn13`만 남기고 `title`·`author`·`imgsrc`·`description`·`toc`·`publisher`·`pages`·`pubDate`는 버린다. `category` → `category_code`(15개 코드 대응표, 없으면 `ETC`). ISBN이 아닌 행은 직접 입력 도서로 옮기고, 그 도서를 참조하는 기록의 회원을 `created_by`로 넣는다. 여러 회원이 참조하면 회원마다 사본을 만들고, 아무도 참조하지 않으면 버린다(16행이라 건별 확인). `genre`·`recommendation_type`은 쟁점 A-4 |
| `children` | `kids.children` | `id` 그대로(identity 시퀀스를 최댓값 다음으로 맞춤), `parent_id` 그대로(`users.id`), `type`은 키즈 앱의 네 값(`영아`·`유아`·`초등저학년`·`초등고학년`)이면 `age_group`으로 옮기고, 아니면 비운다(API가 생년월일로 계산, 건수는 `children_age_group_dropped`). 부모가 고를 수 있는 값이라 계산으로 대신하지 않는다(#50 결정 2026-12-15) |
| `read_books` | `kids.read_books` | 모든 행을 옮긴다. 원본 `child_id`가 NOT NULL이라 모든 행이 자녀 기록이다. `book_id`는 대응표로 변환, 나머지 그대로. `observation_data`는 키 집합만 집계해 확인하고(값은 보지 않음) 외부 도서 정보 키가 있으면 뺀다 |
| `reading_goals` | `kids.reading_goals` | 그대로 |
| `book_scraps` | `book_scraps` | `user_id`, `book_id`(대응표), `created_at`만. `isbn`·`title`·`author`·`imgsrc`·`category` 스냅샷은 버린다. `(user_id, book_id)` 중복은 가장 이른 행만 |
| `literacy_passages` | `kids.literacy_passages` | `embedding` 컬럼을 뺀다(결정 4). 이관 스크립트가 컬럼을 골라 옮기므로 pgvector 없이 옮겨진다. 나머지 그대로 |
| `literacy_questions` | `kids.literacy_questions` | 그대로. 정답(`correct_answer`)은 API가 클라이언트에 보내지 않는다 |
| `literacy_assessments` | `kids.literacy_assessments` | `prescribed_books`(도서 스냅샷 JSON) → `prescribed_isbns text[]`(ISBN만). `passage_snapshot`은 자체 제작 지문이라 그대로 |
| `literacy_item_responses`, `literacy_word_answers` | 같은 이름 | 그대로(현재 0행) |
| `posts`, `comments`, `reports`, `reviews` | 같은 이름 | 구조만. 회원 FK는 `users`, `reviews.book_id`는 `books(uuid)`로. `reviews`는 키즈 API가 연다(0011: `api_kids` SELECT·INSERT, 공개 읽기, 본인·직접 입력 도서 소유 검사 쓰기, 회원당 같은 책에 한 편) |

### 탈퇴와 삭제

- `users`를 참조하는 외래 키는 모두 `ON DELETE CASCADE`다(`kids`와 `books.created_by` 포함). 유예가 끝난 회원은 `users` 행 하나만 지우면 자녀, 자녀 독서 기록, 문해력 진단, 동의 이력, 직접 입력한 도서가 함께 지워진다.
- `books`는 두 종류다. ISBN 도서는 공유 도서 마스터라 `created_by`가 늘 null이고 탈퇴와 관계없이 남는다. 직접 입력 도서(`isbn13` null)는 회원이 만든 데이터라 **만든 회원만 참조한다**. 그래서 `created_by`를 지울 때 함께 지워도 다른 회원의 기록에 영향이 없다. 이 규칙은 DB가 강제한다.
  - `books`에 `CHECK ((isbn13 IS NULL) = (created_by IS NOT NULL))`를 둔다. ISBN 도서는 주인이 없고, 직접 입력 도서는 반드시 주인이 있다.
  - 외래 키 검사는 RLS를 거치지 않으므로 `books_read` 같은 읽기 정책만으로는 막을 수 없다. 도서를 참조하는 테이블(`reading_records`, `book_scraps`, `kids.read_books`, `kids.reviews`)의 INSERT·UPDATE 정책에 `WITH CHECK (book_id IS NULL OR EXISTS (SELECT 1 FROM books b WHERE b.id = book_id AND (b.created_by IS NULL OR b.created_by = user_id)))`를 건다. `book_id`가 없는 기록(키즈 직접 입력 챌린지)은 통과한다. API도 같은 검사를 해서 위반을 400으로 돌려준다.
- `books.id`를 참조하는 외래 키(`reading_records`, `book_scraps`, `kids.read_books`, `kids.reviews`)는 `ON DELETE NO ACTION`이다. `RESTRICT`와 달리 검사가 문장 끝에 이뤄져, 탈퇴 삭제 한 번에 회원의 기록과 직접 입력 도서가 함께 지워져도 오류가 나지 않는다. 다른 회원이 참조하는 도서를 지우려 하면(규칙 위반) 삭제가 실패해 기록 유실을 막는다.
- `literacy_item_responses.assessment_id`는 `ON DELETE SET NULL`이라 문항 정답률 통계는 익명으로 남는다. 추천 테이블에는 회원 식별자가 없어 탈퇴와 관계없다.
- 탈퇴 요청 시각을 `users.deleted_at`에 쓰고, 그동안 API는 로그인을 막는다. 매일 도는 삭제 작업이 7일 지난 회원을 **한 명씩 따로 트랜잭션으로** 지운 뒤 Firebase 계정을 지운다(Apple 토큰은 탈퇴 요청 때 이미 해지했다). 한 회원의 삭제가 실패해도(예: 위 도서 규칙 위반) 다른 회원의 삭제는 진행되고, 실패한 회원은 다음 날 다시 시도하며 작업이 실패로 끝나 알림이 된다. 외부 계정 삭제는 회원 행 삭제와 같은 트랜잭션에서 목록(`account_deletion_tasks`, 대상과 계정 id만)에 넣고, 성공하면 하루 뒤(이미 발급된 토큰이 만료된 뒤) 뺀다(#48, `jobs/delete_accounts.py`).
- 자녀 삭제(탈퇴 없이)는 `kids.children` 행 삭제로 끝난다.

## 3. 키즈 데이터 접근 분리

### 비교

| 방식 | 막는 것 | 한계 |
|---|---|---|
| A. 스키마 분리 + DB 역할 | 성인 기능 코드가 `kids` 테이블에 쿼리하면 DB가 권한 오류를 낸다 | 서비스가 하나라 두 역할을 한 연결이 갖는다. 요청마다 역할을 바꾸는 규칙이 필요하다 |
| B. RLS | 다른 회원의 행을 읽거나 쓰지 못한다(`user_id = app.user_id`) | "어느 앱의 요청인가"는 RLS가 판단할 근거가 없다. 앱 구분 값을 RLS에 넣어도 그 값이 믿을 만해야 한다 |
| C. API 계층 | 키즈 데이터는 `/api/kids/*` 라우터에서만 다룬다. 성인 앱 경로에는 키즈 데이터가 없다 | 코드 실수(성인 기능이 키즈 테이블을 조회) 하나로 뚫린다 |

### 결정: C를 기본으로 하고 A와 B를 방어선으로 겹친다(결정 3)

1. **API 계층(C)**: 키즈 기능은 `app/features/kids/`에만 두고, 라우터 접두어는 `/api/kids`다(기존 경로처럼 `/api/`로 시작). 기능끼리 import하지 않는다는 기존 규칙(`CLAUDE.md`)이 성인 기능의 키즈 모델 사용을 막는다.
2. **스키마와 역할(A)**:
   - `kids` 스키마를 만들고 역할 두 개를 둔다. `api_core`는 `public` 테이블 권한만, `api_kids`는 `kids` 스키마 권한과 아래 표의 `public` 권한만 갖는다.

     | `public` 테이블 | `api_core` | `api_kids` | 키즈 라우터가 쓰는 곳 |
     |---|---|---|---|
     | `users` | SELECT, INSERT, UPDATE, DELETE | SELECT | 보호자 확인. 회원 조회·생성은 인증 의존성이 키즈 경로에서도 `api_core`로 한다([`09-shared-backend.md`](09-shared-backend.md) 2장). RLS는 걸지 않는다 |
     | `categories` | SELECT | SELECT | 도서 생성 때 카테고리 |
     | `books` | SELECT, INSERT, UPDATE(`title`·`authors`·`category_code`만), DELETE(`0008`, 내가 만든 직접 입력 도서만) | SELECT, INSERT | 독서 기록·찜 추가 때 없는 도서 생성(옛 `ensure_book` RPC). 직접 입력 도서 수정·삭제(#72)는 성인·공통 라우터(`api_core`)만 한다 |
     | `book_scraps` | SELECT, INSERT, DELETE | SELECT, INSERT, DELETE | 찜(쟁점 A-3) |
     | `user_consents` | SELECT, INSERT, UPDATE | SELECT(`0013`) | 가입·약관 동의는 앱과 관계없이 공통 계정 라우터(`api_core`)가 쓰고, 키즈 앱도 그 API를 부른다. `api_kids`는 커뮤니티 이용 규약 동의 확인용으로 본인 행만 읽는다 |
     | 그 밖의 `public` 테이블 | 기능별 | 없음 | |

     키즈 라우터에 이 표에 없는 `public` 작업이 필요해지면 `api_core`로 역할을 바꾸지 말고 이 표를 고친다.
   - Cloud Run이 접속하는 로그인 역할은 두 역할의 멤버지만 **자기 권한은 없다**. 요청 트랜잭션 시작 때 키즈 라우터는 `SET LOCAL ROLE api_kids`, 나머지는 `SET LOCAL ROLE api_core`를 건다. 역할을 거는 것을 잊으면 권한 오류로 끝난다(닫힌 쪽으로 실패).
   - 키즈 관리자 API(`/api/v1/kids/admin/*`, `users.is_admin` 회원만)는 `SET LOCAL ROLE api_kids_admin`을 건다(`0014`). 회원 목록 컬럼과 `is_admin` 수정, 커뮤니티 글·댓글·신고·팝업 관리, 통계용 건수(자녀·독서 기록·진단은 `id`·`created_at`만, 문항 응답은 분석 컬럼만)만 갖는다. 자녀 이름·생년월일, 진단 결과 문장, Firebase uid는 읽지 못한다. 본인 행 RLS가 있는 표에는 이 역할만의 읽기·수정 정책을 더했다.
   - 마이그레이션 역할(테이블 주인)은 따로 둔다. 탈퇴 삭제 작업은 같은 로그인으로 `SET LOCAL ROLE api_purge`를 건다(`users` 조회·삭제와 외부 삭제 목록 `account_deletion_tasks` 관리만, 회원 데이터는 읽지 못함). 연관 데이터의 연쇄 삭제는 외래 키가 테이블 주인 권한으로 하므로 `api_purge`에 따로 주지 않는다.
3. **RLS(B)**: 도서 참조 테이블의 INSERT·UPDATE에는 2장 "탈퇴와 삭제"의 직접 입력 도서 소유 검사(`WITH CHECK`)도 건다. 회원 데이터 테이블(`kids.children`, `kids.read_books`, `kids.reading_goals`, `kids.literacy_assessments`, `reading_records` 등)에 `user_id`(또는 `parent_id`) `= current_setting('app.user_id')` 정책을 건다. 성인 `0001_init.sql`의 `(SELECT current_setting(...))` 방식을 따른다. 자녀를 참조하는 키즈 테이블(`read_books`, `reading_goals`, `literacy_assessments`, `guardian_consents`)의 INSERT·UPDATE에는 자녀 소유 검사(그 자녀의 `parent_id = user_id`)도 건다. 외래 키 검사가 RLS를 거치지 않아 `kids.children`의 RLS만으로는 다른 회원의 자녀 id를 넣는 것을 막지 못한다(`0009`). 지문·문항 같은 콘텐츠 테이블은 회원 데이터가 아니라 RLS 대신 역할 권한으로만 막는다.

### 앱 구분

- 같은 Firebase 계정이라 ID 토큰만으로는 키즈 앱과 성인 앱을 구분할 수 없다. 이 격리의 목적은 사용자 본인이 자기 자녀 데이터를 못 보게 하는 것이 아니라, **성인 앱 화면과 코드 경로에 아동 데이터가 섞이지 않게 하는 것**이다. 따라서 1차로는 경로(`/api/kids/*`)로 충분하다.
- 앱 구분을 강제하려면 Firebase App Check 토큰(앱 ID가 들어 있음)을 `/api/kids/*`에서 요구한다. 키즈 앱과 웹만 통과시킨다. 단계적 도입 계획은 [`09-shared-backend.md`](09-shared-backend.md) 4장(쟁점 C-1).

## 4. 결정과 남은 쟁점

### 결정(2026-12-11)

| # | 항목 | 결정 |
|---|---|---|
| 1 | 키즈·성인 독서 기록 | 합치지 않는다. 키즈 앱의 기록(자녀 기록, 원본과 같이 `child_id` 필수)은 `kids.read_books`에, 성인 앱 기록은 `reading_records`에 둔다. 부모 본인 기록이 필요해지면 그때 `child_id`의 NOT NULL을 푼다(2026-12-14, 원본 스키마 확인 뒤). 평점 형식·관찰 기록·직접 입력 챌린지처럼 컬럼이 다르고, 한 테이블이면 성인 쪽 쿼리마다 `child_id IS NULL` 조건에 격리를 맡기게 된다. #52 판정표의 "통합 독서 기록"을 대신한다 |
| 2 | 회원 id와 Firebase uid | 이관 회원은 `users.id = auth.users.id`로 두고, Firebase로 가져올 때(#53) uid도 같은 값으로 지정한다. 키즈 테이블의 회원 참조는 다시 매핑하지 않고 그대로 복사한다 |
| 3 | 키즈 데이터 접근 분리 | 3장 방식: `/api/kids/*` API 계층을 기본으로, `kids` 스키마와 요청마다 `SET LOCAL ROLE`로 바꾸는 DB 역할, 본인 데이터 RLS를 겹친다. 연결 풀을 키즈용과 공통용으로 나누지 않는다(#54 연결 수) |
| 4 | 문해력 지문 임베딩 | `literacy_passages.embedding`은 옮기지 않는다(PM 확인). 임베딩 저장 금지(PM 기준서 §4-1)를 직접 만든 지문에도 적용한다. 지문 56개의 임베딩은 서버가 시작할 때 계산해 메모리에만 두고, 계산하지 못하면 학년이 맞는 지문을 무작위로 고른다(현재 동작과 같음). pgvector는 쓰지 않는다(#51). #52 판정표의 "무손실 이관"에서 이 컬럼만 뺀다 |

### 남은 쟁점

각 항목에 추천안을 적었다. 합의되면 위 결정 표와 #47 본문 `결정 사항`에 옮긴다.

### A. 데이터 구조

1. **이미 성인 앱에도 가입한 키즈 회원**: 같은 사람이 두 `users` 행을 가질 수 있다. 추천: 이관 전에 이메일·제공자 ID로 겹치는 회원 수만 세고, 적으면 수동으로 합친다(#53).
2. **도서 정보 표시**: DB에 제목·표지가 없으므로 기록 목록을 보여 줄 때 ISBN으로 외부 API를 부른다. 예스24 초당 10회 제한이 있어서, 목록 화면은 페이지 단위로 조회하고 결과는 서버 메모리에만 짧게(TTL) 둔다. 캐시를 DB나 Redis에 영구 저장하지 않는다.
3. **`book_scraps` 위치**: 자녀 정보가 없는 회원 데이터라 `public`에 두는 안을 추천한다. 성인 앱에 "찜" 기능으로 보여 줄지는 기획에서 정한다. 키즈 전용으로 두려면 `kids`로 옮긴다. `public`에 두면 `api_kids`에 `book_scraps` 읽기·쓰기 권한을 따로 줘야 한다(3장 권한 표). 키즈 전용으로 정해지면 `kids`로 옮겨 이 예외를 없애는 편이 권한 모델이 단순하다.
4. **키즈 `books.recommendation_type`·`genre`**: 큐레이션 목록이라면 `kids.curated_books(isbn13, recommendation_type, genre)`로 분리하고, 아니면 버린다. 키즈 앱의 사용처를 확인한다(#50).
5. **성인 `books`의 외부 API 캐시 컬럼**: 성인 `0001_init.sql`은 예스24 제목·표지·쪽수를 캐시한다(`source`, `refreshed_at`). 통합 `books`에서는 빼고, 성인 앱 이전(#56) 때 맞춘다.
6. **추천 기록과 회원 연결**: 로그인한 회원이 추천을 받아도 `recommendation_request`에 `user_id`를 넣지 않는 안을 추천한다. 넣으면 고민 원문이 회원 데이터가 되어 탈퇴·열람 요청 대상이 된다. 추천 `schemas.py`와 단계 함수는 그대로다.

### B. 아동 개인정보

1. **보호자 개인정보 컬럼**: `profiles`의 `full_name`, `name`, `phone`, `birthdate`, `email`은 옮기지 않는다(이메일은 Firebase에 있음). 키즈 앱에서 쓰는 곳이 있으면 #50에서 확인한다.
2. **자녀 데이터 보관 기간**: 지금은 자녀 삭제나 탈퇴 때만 지운다. 장기 미사용 계정의 자녀 데이터를 자동으로 지울지 정한다(#36과 함께).
3. **`literacy_assessments.ai_diagnosis_summary`**: 아동에 대한 LLM 평가 문장이다. 보관 기간을 따로 둘지 정한다.
4. **법정대리인 동의 기록(`kids.guardian_consents`)**: 자녀를 추가할 때 한 행을 쓴다. 탈퇴 뒤에도 동의 증빙을 남겨야 하는지는 법무 검토가 필요하다. 지금 설계는 연쇄 삭제다.

### C. 운영·접근

1. **App Check 도입 시점**: → 단계적으로 도입한다. #48에서 서버 검증을 넣고(기본 꺼 둠), 키즈 앱이 App Check를 붙이고(#50, #53) 강제 업데이트 기준 버전이 퍼진 뒤 `/api/kids/*`에 강제한다([`09-shared-backend.md`](09-shared-backend.md) 4장).
2. **추천 테이블 위치**: `public`에 그대로 둔다(옮길 이유가 없다). 테이블 이름도 바꾸지 않는다. → 이후 웹 DB를 따로 관리하기로 해 웹 DB(Neon)로 옮기고 코어 DB에서는 `0012`로 지웠다(#94, 2026-12-21).
3. **폐기 테이블에 기대는 기능**: `get_admin_analytics`(관리자 통계)는 `app_sessions`·`service_usage_logs`를 읽는다. 폐기 후 관리자 통계를 GA4로 대체할지 정한다.
4. **Alembic 순서**: `0004` 공통(`categories`, `users`, `user_consents`, `books`, `book_scraps`, #48 PR 2), `0005` `kids` 스키마와 역할(`kids.children`과 RLS까지, #48 PR 3), 이후 나머지 키즈 테이블과 성인 기록은 머지 순서대로 번호를 잇는다. `0006`은 탈퇴 삭제, `0007`은 성인 기록(`reading_records`, `reading_goals`, #56), `0008`은 직접 입력 도서 수정·삭제 권한과 RLS 정책(#72)이다. `0009`는 나머지 키즈 테이블(독서 기록·목표, 문해력 5개, 법정대리인 동의)과 `api_kids` 권한·RLS, `0010`은 커뮤니티 4개 테이블의 구조만이다(권한·RLS는 커뮤니티 API를 옮길 때, #52). `0011`은 키즈 API(#50)의 `kids.children.age_group`과 `kids.reviews` 권한·RLS·유일 제약이다. `0013`은 커뮤니티 API(#50 7번)의 `posts`·`comments`·`reports` 권한·RLS(공개 읽기, 본인 쓰기, 컬럼 단위 권한으로 공지·상태 컬럼은 막음), `post_likes`·`post_views`·`user_blocks`·`popups`, `user_consents`의 `kids_community`와 `api_kids` 읽기 권한이다. `0003`은 추천의 `llm_rerank`(#57). 키즈 Supabase 마이그레이션과 성인 `0001_init.sql`은 참고만 하고 그대로 옮기지 않는다.

## 참고

- #45 이관 전체, #46 Supabase 조사(스키마·행 수), #48 공용 백엔드 기반, #52 판정표, #53 로그인 통일
- 키즈 스키마: `bookize/bookok-kids`의 `supabase/migrations`(문해력·분석 테이블)와 #46 진행 기록 2(마이그레이션에 없는 11개 테이블의 컬럼)
- 성인 스키마: `bookize/bookok`의 `apps/api/migrations/0001_init.sql`
- 추천 스키마: `migrations/versions/0001`, `0002`
