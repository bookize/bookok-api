# API 명세

공용 백엔드(`bookok-api`)가 웹, 키즈 앱, 성인 앱에 여는 API 요약이다. 기준은 백엔드 OpenAPI(`openapi.json`)이고, 코드 값은 정보나루 코드 체계(Open API 탭)를 따른다. 아래 "단계별 엔드포인트"의 **예정** 항목은 초안이며, 구현되면 OpenAPI가 기준이다. 인증·권한·앱 구분은 [`09-shared-backend.md`](09-shared-backend.md).

## 엔드포인트 (구현됨)

정식 경로는 `/api/v1/*`이다. `bookok-web`·`bookok-kids`·`bookok` 클라이언트가 `/api/v1/*`로 옮겨 가는 전환 기간 동안 구버전 `/api/*` 별칭을 함께 열어 두며, 구버전 경로 응답에는 `Deprecation: true` 헤더가 붙고 `openapi.json`에서는 제외된다.

| 메서드·경로 | 역할 |
| --- | --- |
| `POST /api/v1/recommendations` | 추천 결과 |
| `GET /api/v1/books/{isbn}/libraries?region=` | 소장 도서관·대출 가능 여부 |
| `POST /api/v1/recommendations/{request_id}/feedback` | 추천 피드백(책별 좋아요/이미 읽었어요/별로예요, 책당 1회) |
| `POST /api/v1/recommendations/{request_id}/clicks` | 링크 클릭 기록(예스24 구매 링크) |
| `POST /api/v1/recommendations/{request_id}/profile` | 결과 확인 전 성별·연령대(필수)와 앱 출시 안내 이메일(선택), 추천당 1회 |

## 단계별 엔드포인트

PM 기준서(2026-12-10)의 단계: **1단계 웹 MVP → 2단계 키즈 데이터 이관 → 3단계 일반 앱 디벨롭**. 로그인은 `Authorization: Bearer <Firebase ID 토큰>`(전환기에는 Supabase 토큰도)이고, `/api/v1/kids/*`는 App Check 헤더를 요구할 수 있다(`09-shared-backend.md` 4장). 클라이언트 전환 기간 동안 기존 `/api/*` 별칭은 `Deprecation: true` 헤더와 함께 임시 유지된다.

| 단계 | 메서드·경로 | 역할 | 로그인 | 상태 |
| --- | --- | --- | --- | --- |
| 1 | `POST /api/v1/recommendations` | 추천 | 아니요 | 구현됨 |
| 1 | `GET /api/v1/books/{isbn}/libraries` | 소장 도서관 | 아니요 | 구현됨 |
| 1 | `POST /api/v1/recommendations/{request_id}/feedback`, `POST /api/v1/recommendations/{request_id}/clicks` | 피드백·클릭 | 아니요 | 구현됨 |
| 1 | `POST /api/v1/recommendations/{request_id}/profile` | 결과 확인 전 프로필 | 아니요 | 구현됨 |
| 2 | `POST /api/v1/auth/kakao` | 웹 카카오 로그인. 카카오 인증 코드를 확인하고 Firebase 커스텀 토큰을 준다(아래 "웹 카카오 로그인"). 설정(`KAKAO_REST_API_KEY`, `KAKAO_REDIRECT_URIS`)이 없으면 503 | 아니요 | 구현됨 #119 (기본 꺼짐) |
| 2 | `GET /api/v1/me` | 내 정보(회원 id, 닉네임, 로그인 제공자, 가입 시각). 처음 호출하면 회원을 만든다 | 예 | 구현됨 #48 |
| 2 | `PATCH /api/v1/me` | 닉네임 수정(1~20자, 앞뒤 공백 제거). 관심 도서관은 키즈 앱의 형식을 확인한 뒤(#50) | 예 | 구현됨 #48 |
| 2 | `GET /api/v1/me/consents`, `POST /api/v1/me/consents` | 약관 동의 이력·동의. `consentType`: `terms`·`privacy`·`age14`·`marketing`·`concern_ai`·`kids_terms`·`kids_community`(키즈 커뮤니티 이용 규약, 옛 앱 `eula_agreed_at`, #50), `app`: `kids`·`adult`·`web`. 동의할 때마다 1행을 쌓는다. 재동의가 필요한지 알리는 값과 동의 철회는 약관 버전 관리를 정한 뒤 | 예 | 구현됨 #48 |
| 2 | `DELETE /api/v1/me` | 탈퇴 요청(7일 유예, 재인증). 응답 `deletedAt`·`purgeAfter`. Apple로 로그인한 적 있는 회원은 본문에 `app`과 `appleAuthorizationCode`(탈퇴 직전 다시 받은 code)를 보내고, 없거나 잘못되면 400 `invalid_input`. Apple 해지가 실패하면 503이고 탈퇴하지 않는다 | 예 | 구현됨 #48 |
| 2 | `POST /api/v1/me/restore` | 유예 중 복구(탈퇴하지 않은 회원에게는 아무 일도 하지 않음). 유예 중에도 부를 수 있는 유일한 API | 예 | 구현됨 #48 |
| 2 | `GET /api/v1/kids/children`, `PATCH /api/v1/kids/children/{child_id}` | 자녀 목록·수정(`name`·`nickname`, 앞뒤 공백 제거 후 1~30자, 하나 이상). 남의 자녀는 404 `not_found`. `KIDS_CLOUDSQL_ENABLED`가 켜져 있으면 Cloud SQL, 꺼져 있으면 전환기 Supabase를 읽고 쓴다(`KIDS_SUPABASE_ENABLED`도 꺼져 있으면 503, Supabase로는 이름·별명만 고친다). App Check 헤더 `X-Firebase-AppCheck`(모드 `APP_CHECK_MODE_KIDS`, 기본 `off`) | 예 | 구현됨 #48 (기본 꺼짐) |
| 2 | `POST /api/v1/kids/children`, `DELETE /api/v1/kids/children/{child_id}` | 자녀 추가·삭제. 추가 요청은 `name`(필수, 1~30자), `birthdate`, `gender`(`남아`·`여아`·null), `preferredTopics`(최대 3개, 각 1~20자), `ageGroup`(`영아`·`유아`·`초등저학년`·`초등고학년`, 없으면 생년월일로 정함), `guardianConsentVersion`(필수, 법정대리인 동의 기록 1행). 부모당 10명까지(넘으면 409 `child_limit_reached`). 삭제하면 그 자녀의 기록·목표·진단·동의 기록이 함께 지워진다(204). 자녀 응답에 `ageGroup`이 더해졌다(저장값, 없으면 생년월일로 계산: 연도 차이 0~4 영아, 5~7 유아, 8~10 초등저학년, 11~13 초등고학년). `PATCH`도 `birthdate`·`gender`·`preferredTopics`·`ageGroup`을 받는다(null로 지움, 이름·별명은 null 불가) | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `GET·POST /api/v1/kids/children/{child_id}/read-books`, `GET .../read-books/summary` | 자녀 독서 기록. 등록은 책 기록(`isbn13`, `rating` 1~5, `difficultyRating` `쉬움`·`적당`·`어려움`, `readingTimeMinutes` 0~1440, `observation`: 관찰 문항 10개 키의 답 0~500자)이나 오늘의 독서 챌린지(`challenge: {title 1~300자, review 0~500자}`, 자녀마다 한국 날짜로 하루 한 번, 넘으면 409 `challenge_already_done`) 중 하나. 읽은 시각은 서버가 정한다. 같은 자녀·같은 책은 409 `duplicate_record`, 예스24에 없는 ISBN은 404 `book_not_found`. 목록은 읽은 시각 최신순 커서(`limit` 기본 30·최대 50, `isbn13`으로 그 책만), 항목의 `book`(챌린지는 null)은 예스24에서 채운다. 요약은 `totalCount`·`thisMonthCount`·`lastMonthCount`·`categoryCounts`·`readDates`(최근 90일 한국 날짜). 등록은 회원당 분당 30회. 수정·삭제는 앱 화면이 없어 두지 않는다 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `GET·POST /api/v1/kids/children/{child_id}/reading-goals`, `PATCH·DELETE /api/v1/kids/reading-goals/{goal_id}` | 자녀 독서 목표. `goalType`(`weekly` 7일·`monthly` 31일 이내, 시작·끝 포함), `targetBooks` 1~100, `startDate`·`endDate`, `isActive`. 항목의 `readCount`는 그 기간(한국 날짜)에 그 자녀가 기록한 수(챌린지 포함). 목록 `?active=true\|false`. 기간이 맞지 않으면 400(`field`: `endDate`) | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `GET /api/v1/kids/scraps`, `PUT·DELETE /api/v1/kids/scraps/{isbn13}` | 찜(회원 단위, `public.book_scraps`). 목록은 찜한 시각 최신순 커서(`isbn13`으로 찜했는지 확인), 책 정보는 예스24. `PUT`·`DELETE`는 이미 그 상태여도 204. 찜하기는 회원당 분당 30회 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `GET·POST /api/v1/kids/books/{isbn13}/reviews` | 서평. 책별로 모든 회원에게 공개(작성자는 닉네임만, `isMine`). 목록은 최신순 커서(`limit` 기본 20·최대 50)와 책 전체 기준 `averageRating`·`totalCount`·`ratingCounts`. 쓰기는 `rating` 1~5와 `reviewText` 1~1000자 모두 필수, 회원당 같은 책에 한 편(409 `already_reviewed`), 회원당 분당 30회. 수정·삭제는 앱 화면이 없어 두지 않는다 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `GET /api/v1/kids/books`, `GET /api/v1/kids/books/rankings`, `GET /api/v1/kids/books/{isbn}` | 키즈 도서 검색·홈 목록·상세. 예스24 분류(`sourceCategory`)에 어린이·유아·초등·청소년이 들어 있는 책만 내린다(키즈 앱 규칙). 검색(`q` 1~100자, `page` 1~20)은 예스24 검색 한 쪽(50권)을 거른 결과라 0~50권이고, 전체 건수 대신 `hasNext`를 준다(10분 캐시). 홈 목록은 예스24 어린이(`age=child`, 기본)·유아(`toddler`)와 세부 연령(`age_0_3`·`age_4_6`·`grade_1_2`·`grade_5_6`, 키즈 앱 홈의 연령별 탭) 카테고리의 베스트셀러(`kind=bestseller`, 기본)·신간(`new`) 최대 20권(1시간 캐시). 상세는 ISBN-13·10을 받고 키즈 분류가 아니면 없는 책과 같이 404 `not_found`(6시간 캐시). 책 필드는 `GET /api/v1/books`와 같다. 세 경로가 회원당 분당 60회를 나눠 쓴다. 옛 RPC `ensure_book`은 독서 기록·찜 등록이 `isbn13`만 받아 서버가 처리하므로 따로 두지 않는다 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `POST /api/v1/kids/children/{child_id}/literacy/sessions`, `POST .../literacy/word-answers`, `GET·POST .../literacy/assessments` | 문해력 진단(키즈 Edge `literacy-test` 대체). 시작은 `gradeLevel`(0 유아, 1~6 초등 학년)을 받아 지문 하나와 검수된 문항을 낸다(최근 10회에 푼 지문은 되도록 빼고 자녀 `preferredTopics` 우선). 정답·근거·해설은 주지 않고 보기는 세션마다 섞으며, 그 학년 낱말 문항이 6개 이상이면 낱말 퀴즈 6문항(`wordQuestions`)이 지문 어휘 문항을 대신한다. `sessionToken`(2시간)을 확인·제출에 보낸다. 낱말 확인은 첫 답만 인정해 정답·해설을 준다. 제출(`readingTimeSeconds`, `answers[]`: `questionId`·`selected` -1~3·`timeSpentSec`·`unsure`)은 채점(영역 점수 = 정답 비율, 총점 = 네 영역 평균, 읽기 시간은 서버 경과 시간까지)해 저장하고, AI 총평(5초, 아이 이름은 보내지 않음, 실패하면 템플릿)과 예스24 키즈 분류 보완 도서 최대 3권(이미 읽은 책·세트·문제집 제외, DB에는 ISBN만)을 붙여 돌려준다. 세션마다 한 번(409 `already_submitted`). 이력은 최신순 커서(`limit` 기본 10·최대 30). 오류: 남의 자녀 404 `not_found`, 지문 없음 404 `passage_not_found`, 문항 미비 503 `questions_not_ready`, 토큰 불일치·만료 400 `invalid_session`. 시작 20회·확인 120회·제출 10회/회원·10분. `KIDS_LITERACY_SESSION_SECRET`이 없으면 503 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `GET·POST /api/v1/kids/posts`, `GET·DELETE /api/v1/kids/posts/{post_id}`, `GET·POST .../posts/{post_id}/comments`, `DELETE /api/v1/kids/comments/{comment_id}`, `PUT·DELETE .../posts/{post_id}/like` | 키즈 커뮤니티 글·댓글·좋아요·조회수(옛 앱의 Supabase 직접 호출 대체). 모두 공개, 작성자는 닉네임만(회원 id 없음, `isMine`). 목록은 공지가 먼저, `sort=latest`(기본)·`popular`(조회수순), `category`(`유아동 독서 고민`·`유아동 교육 고민`·`자유게시판`), `q`(제목·본문, 1~50자), `page`(1~100, 한 쪽 20개, `hasNext`). 상세를 열면 조회로 센다(회원당 한 번). 좋아요도 회원당 한 번이고 `PUT`·`DELETE`는 이미 그 상태여도 성공(`{liked, likeCount}`). 글쓰기는 `category`·`title`(1~100자)·`content`(1~5000자)·`imageKey`(선택), 댓글은 `content`(1~1000자)·`parentId`(같은 글의 원댓글에만 답글). 글·댓글 쓰기는 `kids_community` 동의가 없으면 403 `community_terms_required`. 지우기는 본인 것만(지우기 표시, 남의 것·없는 것은 404). 지운 원댓글은 답글이 남아 있으면 `isDeleted` 자리로 보인다. 댓글 목록은 오래된 순 커서(`limit` 기본 50·최대 100). 지운 글·내가 차단한 회원의 글·댓글은 빠지고 상세는 404. 회원당 글 10분 10회, 댓글 10분 30회, 좋아요 분당 60회 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `POST /api/v1/kids/community/images`, `GET /api/v1/kids/posts/{post_id}/image` | 커뮤니티 이미지(옛 Supabase Storage `post_images` 대체). 올리기는 요청 본문에 파일 그대로(멀티파트 아님) JPEG·PNG 5MB까지, 형식은 파일 앞부분으로 판단(아니면 400 `invalid_image`, 크면 413 `image_too_large`). 촬영 위치·기기 등 메타데이터를 지우고(JPEG 회전 정보만 남김) 공개 접근을 막은 버킷에 저장해 `imageKey`를 준다. 보기는 글을 볼 수 있는 회원에게만 서버가 전달한다(로그인·App Check 헤더 필요, `Cache-Control: private, max-age=86400`). 글 상세의 `imageUrl`이 이 경로다. 버킷이 없으면 503. 올리기 회원당 10분 10회 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `POST·GET /api/v1/kids/reports` | 신고·문의. 신고는 `targetType`(`post`·`comment`)·`targetId`·`content`(사유 1~1000자), 대상이 없거나 볼 수 없으면 404. 문의는 `type=inquiry`·`title`·`content`. 목록은 내 것만 최신순 커서, `status`(`pending`·`resolved`·`rejected`)와 `replyContent`는 관리자 API가 쓴다. 회원당 시간당 20회 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `POST·GET /api/v1/kids/blocks`, `DELETE /api/v1/kids/blocks/{block_id}` | 작성자 차단(옛 앱은 기기 저장소). `postId` 또는 `commentId`로 그 작성자를 차단하고 그 글·댓글을 자동 신고한다(옛 앱과 같음). 이미 차단했어도 204, 내 글·댓글은 400 `cannot_block_self`. 목록은 차단 id와 지금 닉네임만(회원 id 없음). 회원당 시간당 20회 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `GET /api/v1/kids/popups/current` | 앱 첫 화면 팝업(옛 `popups` 직접 조회 대체). 사용 중이고 만료되지 않은 것 중 가장 최근 하나, 없으면 `{"popup": null}`. "하루 동안 보지 않기"는 앱이 기기에 저장. 팝업 관리는 관리자 API | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `GET /api/v1/kids/admin/stats`, `GET .../admin/literacy-items`, `GET·PATCH .../admin/users[/{user_id}]`, `GET·PATCH .../admin/reports[/{report_id}]`, `GET·POST .../admin/posts`, `GET·PATCH .../admin/posts/{post_id}`, `GET .../admin/posts/{post_id}/image`, `GET·PATCH .../admin/comments[/{comment_id}]`, `GET·POST·PATCH .../admin/popups[/{popup_id}]` | 키즈 관리자 API(옛 키즈 웹 관리자의 Supabase 직접 조회 대체, bookok-web `/admin`이 부름). `users.is_admin` 회원만(아니면 403 `admin_required`), DB는 관리자 역할 `api_kids_admin`(`0014`). 통계는 우리 DB 건수(`period` `today`·`7d`·`30d`·`all`, 회원·자녀 등록 회원·자녀·독서 기록·진단·글·댓글·신고의 전체와 기간 건수, 처리 대기 신고), 문항 분석은 검수된 문항별 응답 수·정답률·모르겠어요 비율·변별도와 재검수 표시(옛 `get_literacy_item_analytics`, `gradeLevel`). 회원은 목록(닉네임 검색·관리자만, 자녀 수·글 수)과 관리자 지정·해제(자기 해제는 400 `cannot_change_self`). 신고·문의는 대기 먼저 최신순, 대상 글·댓글의 지금 상태와 함께, 처리(`resolved`, 답변 필수)·반려(`rejected`). 글은 지운 글 포함 목록·상세(조회수로 세지 않음)·공지 쓰기(작성자 '북콕 운영팀')·공지 지정·숨김·복구, 숨긴 글 이미지도 본다. 댓글은 목록·숨김·복구. 팝업은 목록·만들기·고치기(보낸 필드만, https 주소만). 목록은 `page`(한 쪽 20개)와 `total`. 도서 메뉴는 옛 키즈 도서 표를 옮기지 않아 두지 않는다. 회원 정지는 출시 뒤 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `POST /api/v1/kids/librarian/messages`, `POST /api/v1/kids/children/{child_id}/consult` | 키즈 AI 사서 채팅·자녀 독서 고민 상담(키즈 Edge `chat`의 사서·상담 모드 대체, 앱이 프롬프트를 보내던 expert 모드는 두지 않음). 사서는 `message`(1~1000자)와 `history`(최대 10개, `user`·`assistant`), 상담은 `question`(1~1000자). 질문으로 예스24를 검색해 키즈 분류·표지 있는 책 최대 10권을 후보로 AI에 주고, 답의 ISBN 태그 중 후보에 있는 책만 `books`(최대 3권)로 내린다(태그는 `reply`에서 지움, 지어낸 책 없음). 상담은 서버가 자녀 나이(생년월일, 없으면 연령 구분)·기록 수·최근 읽은 책 5권을 맥락으로 넣고, 아이 이름은 AI에 보내지 않고 답에서만 채운다. AI 장애는 503, 대화는 저장하지 않는다. 두 경로 합쳐 회원당 10분 30회 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `POST /api/v1/kids/children/{child_id}/reading-analysis`, `POST /api/v1/kids/children/{child_id}/reading-plan` | 자녀 독서 성향 분석·AI 코치 한마디(키즈 Edge `chat` expert 모드의 분석·코치 프롬프트 대체), 4주 독서 플랜(Edge `reading-plan` 대체). 프롬프트는 서버가 DB 기록으로 만든다. 분석은 본문 없이 최근 읽은 책 5권(예스24 제목·분류·책 소개 300자, 별점·난이도·부모 관찰 기록)으로 `summary`(마크다운)·`scores`(어휘력·이해력·상상력·탐구심·독서습관 0~100, AI 추정 참고 수치)·`keywords`(최대 5)·`recommendedCategory`(7개 분야 중 하나)·`coachingMessage`를 내린다. 기록이 없으면 409 `no_read_books`. 플랜은 `keywords`·`missingGenres`(각 최대 10개, 1~30자)를 받고 최근 기록 30건으로 서버가 월간 권수·평균 난이도·평균 별점을 계산해 4주 계획을 내린다(책은 제목이 아니라 유형만 제안, 기록이 없어도 만든다). 아이 이름은 AI에 보내지 않고 결과에서만 채운다. AI·예스24 장애는 503(기록이 있는데 예스24 장애로 책을 못 읽어도 409가 아니라 503), 모양이 맞지 않는 응답은 기본 결과. 결과는 저장하지 않는다. 경로마다 회원당 10분 20회 | 예 | 구현됨 #50 (기본 꺼짐) |
| 2 | `GET /api/v1/kids/children/{child_id}/recommendations` | 자녀 맞춤 추천 도서(키즈 Edge `recommendations`의 InterestPicks·홈 맞춤 추천 대체). 앱은 관심사·나이를 보내지 않고 서버가 자녀의 `preferred_topics`(관심사 9종 중 최대 3개)와 나이(생년월일, 없으면 연령 구분)를 읽는다. 관심사가 있으면(`basis=interests`) 관심사마다 정보나루 연령별 인기대출(나이 ±1, 관심사 KDC, 180일)과 키워드 검색으로 후보를 고르고(ISBN·서명·분류·대출 수만 사용, `bookImageURL` 안 씀) 예스24로 보강해 키즈 분류·표지 있음·세트 아님만 관심사당 최대 8권, 묶음끼리 겹치는 책은 뺀다. 느린 인기대출 조회는 2.5초만 기다리고 뒤에서 캐시(6시간)를 채운다. 관심사가 없으면(`basis=age`) 연령 구간 검색어(유아·초등 저학년·초등 고학년, 성별은 넣지 않음)로 예스24를 검색해 `sort=popular`(판매순, 기본)·`latest`(신간순) 8권. 정보나루 장애는 그 관심사만 빈 목록, 예스24 장애는 503. 사서 추천·수상작 탭은 `GET /api/v1/kids/books?q=`를 쓴다. 회원당 10분 30회 | 예 | 구현됨 #50 (기본 꺼짐) |
| 3 | `GET /api/v1/categories` | 표준 카테고리 15개 | 아니요 | 구현됨 #56 |
| 3 | `GET /api/v1/books`, `GET /api/v1/books/{isbn}`, `GET /api/v1/books/rankings` | 도서 검색(`?q=&page=`, 구 `/api/books/search`)·상세·베스트셀러/신간(`?kind=bestseller\|new`, 구 `/api/books/home`) (예스24 프록시, 키즈 앱도 사용) | 아니요 | 구현됨 #56 |
| 3 | `GET·POST /api/v1/reading-records`, `GET·PATCH·DELETE /api/v1/reading-records/{record_id}` | 성인 독서 기록. 책은 `isbn13`(검색해서 고른 책) 또는 `bookId`(직접 입력 도서) 중 하나. 목록은 읽은 날짜 최신순 커서 방식(`limit` 기본 30·최대 50). 필터는 `year`·`month`·`category`·`isbn13`(숫자 13자리, 하이픈 없이. 직접 입력 도서는 빠짐)이고 함께 쓰면 AND. ISBN 도서의 제목·표지는 응답을 만들 때 예스24에서 채우고, 조회에 실패한 책은 `book.title` 등이 `null`(기록은 그대로). 같은 책·같은 날은 409 `duplicate_record`, 예스24에 없는 ISBN은 404 `book_not_found`, 남의 기록은 404 `not_found`. 등록은 회원당 분당 30회 | 예 | 구현됨 #56 |
| 3 | `POST /api/v1/manual-books` | 직접 입력 도서 등록(제목 필수 1~300자, 저자·카테고리 선택, 쪽수·표지는 받지 않음). 응답의 `id`를 기록 등록의 `bookId`로 쓴다. 만든 회원만 볼 수 있고 탈퇴하면 함께 지워진다. 회원당 분당 30회 | 예 | 구현됨 #56 |
| 3 | `GET /api/v1/manual-books`, `PATCH·DELETE /api/v1/manual-books/{book_id}` | 내 직접 입력 도서 관리. `GET`은 내가 만든 도서만 최신순 최대 100권(페이지 없음, 응답 `items`는 등록 응답과 같은 모양)이고, 같은 제목·저자도 막지 않으므로 각각 별도 항목이다. `PATCH`는 `title`·`authors`·`category` 중 보낸 것만 바꾼다(제목·카테고리는 null 불가, 저자는 null·빈 목록으로 지운다, 바꿀 내용이 없으면 400). 이미 기록에 쓰인 도서도 고칠 수 있고 기록 목록의 책 정보와 직접 지정이 없는 기록의 통계 카테고리에 바로 반영된다. `DELETE`는 기록이나 찜이 쓰고 있으면 409 `book_in_use`(그 기록부터 지운다, 기록과 함께 지우지 않는다). 남의 도서·ISBN 도서·없는 id는 모두 404 `not_found`(쓰는 중인지도 알리지 않는다). DB 권한은 마이그레이션 `0008`이 `api_core`에 더한다(수정은 제목·저자·카테고리 컬럼만, 정책은 내가 만든 직접 입력 도서만) | 예 | 구현됨 #72 |
| 3 | `GET /api/v1/reading-goals`, `PUT·DELETE /api/v1/reading-goals/{year}` | 성인 연간 독서 목표(한 해에 하나, 연도 1900~2100). `GET`은 내 목표를 연도 내림차순 `items`로 주고 `?year=`로 한 해만 볼 수 있다. `PUT`은 `{"targetCount": 1~1000 정수}`로 그 해 목표를 정한다(없으면 만들고 있으면 덮어쓴다, 지난 연도도 가능). 각 항목은 `year`·`targetCount`·`readCount`이고 `readCount`는 그 해 읽은 기록 건수(`GET /api/v1/reading-records/stats`의 `totalCount`와 같은 기준)다. 진행률은 앱이 `readCount / targetCount`로 계산한다(목표를 넘으면 1을 넘는다). 범위를 벗어나면 400 `invalid_input`(`field`: `year`·`targetCount`), 없는 해를 지우면 404 `not_found`. 키즈 목표(`/api/v1/kids/reading-goals`)와 별개. DB만 쓰고 외부 호출이 없어 호출 제한은 두지 않는다 | 예 | 구현됨 #73 |
| 3 | `GET /api/v1/reading-records/stats` | 내 독서 통계(구 `GET /api/stats`). 쿼리 `period`(`all` 기본·`year`·`month`), `year`, `month`. 읽은 책 수, 평균 평점, 기간별 막대(전체=연도, 연=월, 월=일), 카테고리별(기록의 직접 지정 우선)·평점별 분포, 기록이 있는 연도 목록. `period`의 값 없는 `year`·`month`는 생략. 잘못된 기간은 400 `invalid_input`(`field`: `period`·`year`·`month`). 옛 앱의 읽은 쪽수(`totalPages`)는 쪽수를 저장하지 않는 설계라 뺐다. DB만 읽고 예스24를 부르지 않는다 | 예 | 구현됨 #56 |
| 3 | `POST /api/v1/librarian/messages` | AI 사서 채팅. 요청 `{message(1~1000자), history[{role: user·assistant, content(1~2000자)}](최대 20개, 오래된 것부터, 이번 message 제외)}`, 응답 `{content}`. **서버는 대화를 저장하지 않는다**(앱이 최근 대화를 `history`로 보내고, 서버는 4000자 안의 최근 것만 쓴다). 내 독서 기록 요약(기록 건수·올해 건수·평균 평점·많이 읽은 분야 3개, 제목·후기는 제외)을 대화 맥락으로 쓴다. 책 제목·저자를 지어내지 않도록 특정 책 추천 요청은 앱의 추천 화면으로 안내한다. 회원당 하루 30회(한국 시간 자정 초기화, 형식이 틀린 요청도 센다, 지금은 인스턴스 1개 기준 #54), 초과 시 429 `rate_limited`(`reason`: `daily`). 입력 오류는 400 `invalid_input`(`field`: `message`·`history`·`role`·`content`), AI 장애는 503 `upstream_unavailable`(대체 답을 만들지 않는다). 대화 내용은 로그에 남기지 않는다. `concern_ai` 동의는 아직 확인하지 않는다(앱의 동의 기록 bookok#18 이후) | 예 | 구현됨 #70 |
| 3 | 추천 API에 독서 기록 반영 | 로그인 회원의 독서 기록을 `POST /api/v1/recommendations` 결과에 반영하는 개인화 추천. 추천 `schemas.py`·단계 함수가 바뀔 수 있어 BE 3명 합의가 필요하다(`CLAUDE.md`, `docs/05-roles.md`). 채팅의 개인화(위 행)와는 별개다 | 예 | 예정 #81 |

- 경로 이름은 구현 이슈에서 확정한다. 정식 경로는 `/api/v1/*`를 쓰며(구버전 `/api/*` 별칭은 `Deprecation: true` 헤더와 함께 전환기 동안만 유지), 키즈 데이터는 `/api/v1/kids/*`에만 두고 성인 앱 전용 접두어는 두지 않는다.

## 추천

```json
// POST /api/v1/recommendations 요청
{
  "concern": "이직을 고민 중인데 용기가 나지 않아요"
}
```

```json
// 응답 200
{
  "requestId": "6f1c2e7a-…",
  "concernApplied": true,
  "items": [
    {
      "isbn": "9791100000000",
      "title": "…",
      "author": "…",
      "coverUrl": "…",
      "pages": 248,
      "reason": "…",
      "reasonType": "llm",
      "buyUrl": "…"
    }
  ]
}
```

**요청 필드**

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `concern` | string | 필수 | 고민. 빈 문자열 불가, 최대 500자 |

연령·분야·분량은 받지 않는다. 예전 웹이 보내는 `ageGroup`·`kdc`·`pageRange`는 보내도 무시한다(전환기 호환). 고민에서 LLM이 검색어 1\~3개를 뽑아 예스24 검색으로 후보(최대 30권)를 모으고, LLM이 고민과의 적합도로 3권을 고른다.

**응답 필드**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `requestId` | string(uuid) | 추천 요청 ID. 피드백·클릭에 씀 |
| `concernApplied` | boolean | `false`면 재순위 LLM 장애로 검색 결과 순 3권(프런트는 고민 미반영을 알림) |
| `items` | Item\[\] (0\~3개) | 추천 책, 순위 순 |
| `items[].isbn` | string(13자리) | ISBN-13 |
| `items[].title` | string | 제목 |
| `items[].author` | string | 저자 |
| `items[].coverUrl` | string(URL) | 예스24 표지 |
| `items[].pages` | integer \| null | 쪽수. 예스24에 없으면 `null` |
| `items[].reason` | string | 추천 이유 |
| `items[].reasonType` | string | `llm` / `template`(LLM 장애·검사 실패 시 템플릿 문장) |
| `items[].buyUrl` | string(URL) | 예스24 상품 상세 링크. 출처 표기와 함께 표시 |

## 결과 확인 전 프로필

```json
// POST /api/v1/recommendations/{request_id}/profile 요청
{ "gender": "female", "ageGroup": "30", "email": "reader@example.com" }
```

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `gender` | string | 필수 | `female` / `male` / `none`(선택 안 함) |
| `ageGroup` | string | 필수 | 정보나루 연령 코드: 8(초등) / 14(청소년) / 20 / 30 / 40 / 50 / 60(60세 이상) |
| `email` | string | 선택 | 앱 출시 안내를 받을 이메일. 빈 문자열은 보내지 않은 것으로 본다. 최대 254자 |

- 성공하면 204(본문 없음). 추천(`requestId`)당 1회(다시 보내면 409 `already_submitted`), 없는 `requestId`면 404. 추천 결과에는 영향을 주지 않는다
- 성별·연령대는 추천 기록과 함께 익명 집계에 쓴다. 이메일은 앱 출시 안내에만 쓰고, 안내를 보낸 뒤 `jobs/purge_emails.py`로 지운다(90일 자동 삭제 대상 아님)
- 피드백·클릭과 같은 IP당 1분 한도를 쓴다. 구버전 별칭 `POST /api/recommendations/{request_id}/profile`
- 프로필 저장이 실패해도(404·409·429·5xx·네트워크 오류) 웹은 결과를 그대로 보여 준다. 추천 응답은 저장이 실패해도 200으로 나가므로(이때 `requestId`의 추천 행이 없어 404), 프로필 성공을 결과 공개의 조건으로 삼으면 사용자가 결과를 못 본다

## 소장 도서관

```json
// GET /api/v1/books/9791100000000/libraries?region=11230 응답 200
{
  "status": "ok",
  "baseDate": "2026-11-23",
  "libraries": [
    {
      "name": "…도서관",
      "address": "…",
      "homepage": "…",
      "latitude": 37.5810398,
      "longitude": 126.982952,
      "loanAvailable": true
    }
  ]
}
```

**요청**

| 위치 | 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- | --- |
| 경로 | `isbn` | string(13자리) | 필수 | 추천 결과의 ISBN |
| 쿼리 | `region` | string | 필수 | 정보나루 세부지역 코드 5자리(dtl\_region, 코드표에 있는 값만). 동네를 입력했고 사용자가 책의 소장 도서관을 펼칠 때만 호출 |

**응답 필드**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `status` | string | `ok` / `none`(소장처 없음) / `unavailable`(정보나루 장애) |
| `baseDate` | string(YYYY-MM-DD) | 대출 가능 여부 기준일(전날) |
| `libraries` | Library\[\] (0\~5개) | 소장 도서관 |
| `libraries[].name` | string | 도서관 이름 |
| `libraries[].address` | string | 주소 |
| `libraries[].homepage` | string(URL) \| null | 도서관 홈페이지. 소장 도서관 링크 클릭은 아직 기록하지 않는다 |
| `libraries[].latitude` | number \| null | 위도(정보나루 `latitude`, 값이 없으면 `null`) |
| `libraries[].longitude` | number \| null | 경도(정보나루 `longitude`, 값이 없으면 `null`) |
| `libraries[].loanAvailable` | boolean \| null | `baseDate` 기준 대출 가능 여부(확인 실패 시 `null`) |

## 추천 피드백

```json
// POST /api/v1/recommendations/{request_id}/feedback 요청
{
  "isbn": "9791100000000",
  "vote": "like"
}
```

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `request_id` (경로) | string(uuid) | 필수 | 추천 응답의 `requestId` |
| `isbn` | string(13자리) | 필수 | 그 추천에 있던 책 |
| `vote` | string | 필수 | `like`(좋아요) / `already_read`(이미 읽었어요) / `dislike`(별로예요) |

- 성공하면 204(본문 없음). 책당 1회, 수정·취소 없음(같은 책에 다시 보내면 409). 없는 `requestId`이거나 그 추천에 없던 `isbn`이면 404. 추천 조건은 서버가 저장된 요청에서 찾으므로 보내지 않는다(구버전 `POST /api/feedback`은 본문에 `requestId` 포함)
- `already_read`는 추천 품질이 아니라 중복 추천을 보여 주는 값이라, 긍정률에는 넣지 않고 따로 집계한다([기획 > 품질 기준](01-intent.md))

## 링크 클릭

```json
// POST /api/v1/recommendations/{request_id}/clicks 요청
{
  "isbn": "9791100000000",
  "target": "buy"
}
```

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `request_id` (경로) | string(uuid) | 필수 | 추천 응답의 `requestId` |
| `isbn` | string(13자리) | 필수 | 누른 링크의 책 |
| `target` | string | 필수 | `buy`(예스24 구매 링크). 소장 도서관 링크는 이번 범위가 아니라 `library`는 400 |

- 성공하면 204(본문 없음). 같은 책을 여러 번 눌러도 매번 기록한다. 없는 `requestId`이거나 그 추천에 없던 `isbn`이면 404(구버전 `POST /api/clicks`은 본문에 `requestId` 포함)
- 프런트는 `navigator.sendBeacon`으로 보내고 응답을 기다리지 않는다. 실패해도 이동은 막지 않는다
- `sendBeacon(url, JSON.stringify(body))`는 `Content-Type: text/plain`으로 가므로, 이 엔드포인트는 `text/plain` 본문도 JSON으로 읽는다(`application/json`도 그대로 받는다). 피드백은 `application/json`만 받는다

## 웹 카카오 로그인 `POST /api/v1/auth/kakao`

Firebase `oidc.kakao`에는 클라이언트 ID를 하나(키즈 앱의 네이티브 앱 키)만 넣을 수 있어, 웹은 `signInWithPopup(oidc.kakao)` 대신 이 API를 쓴다(#119). 앱에서 카카오로 가입한 회원은 웹에서도 같은 Firebase uid로 로그인된다.

1. 웹이 `state`와 `nonce`를 만들어 카카오 인가 요청(`https://kauth.kakao.com/oauth/authorize`, `client_id`는 REST API 키, `scope=openid`)을 연다
2. 돌아온 `state`가 같은지 **웹이** 확인하고, `code`를 이 API로 보낸다
3. 받은 `customToken`을 `signInWithCustomToken`에 넣는다. 이후는 다른 로그인과 같다(ID 토큰으로 `/api/v1/me` 등 호출)

```json
// 요청
{"code": "…", "redirectUri": "https://www.bookok.kr/admin/kakao/callback", "nonce": "…"}
// 응답 200
{"customToken": "eyJ…"}
```

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `code` | string(1~2048자) | 필수 | 카카오 인증 코드(한 번만 쓸 수 있다) |
| `redirectUri` | string(1~2048자) | 필수 | 인가 요청에 쓴 주소. 서버 설정 `KAKAO_REDIRECT_URIS`에 정확히 일치해야 한다 |
| `nonce` | string(1~256자) | 필수 | 인가 요청에 넣은 값 |

- 오류: 400 `invalid_input`(등록하지 않은 주소는 field `redirectUri`), 401 `kakao_login_failed`(코드 거절·ID 토큰 검증 실패, 카카오 로그인을 처음부터 다시), 403 `account_disabled`(정지된 회원), 429 `rate_limited`(IP 하나당 1분에 10회, 실패 포함, `Retry-After`), 503(꺼져 있음, 카카오·Firebase 장애)
- 탈퇴 유예 회원에게도 토큰을 준다. 이후 `/api/v1/me`가 403 `account_deleted`를 준다(다른 로그인과 같다)
- 이메일은 받지도 저장하지도 않는다. 같은 이메일의 다른 회원과 자동으로 합치지 않는다

## 키즈 Android Apple 로그인 콜백 `POST /api/v1/auth/apple/callback`

앱이 아니라 Apple 로그인 화면이 브라우저로 부른다. iOS는 네이티브 로그인이라 쓰지 않는다.

1. 앱이 Services ID와 이 주소를 넣어 Apple 로그인 화면을 연다(`response_mode=form_post`)
2. Apple이 폼으로 보낸 값 중 `state`·`code`·`id_token`·`error`만 303으로 앱에 넘긴다: `intent://apple-callback?…#Intent;scheme=com.bookok.kr;package=com.bookok.kr;end`
3. 앱이 `state`를 확인하고 Firebase에 로그인한다. 탈퇴할 때는 `code`를 `app=web`과 함께 `DELETE /api/v1/me`로 보낸다

- 서버는 값을 검증하거나 저장하지 않는다. 이름·이메일(`user`)은 넘기지 않는다
- 오류: 400 `invalid_input`(`state` 없음은 field `state`, 16KiB 초과·잘못된 형식은 field `body`)

## 공통 규칙·오류

| HTTP | 경우 | 본문 |
| --- | --- | --- |
| 400 | 입력 검증 실패 | `{"error": "invalid_input", "field": "kdc"}` |
| 429 | 요청 제한 초과(`Retry-After` 헤더) | `{"error": "rate_limited"}`, 추천과 로그인 회원 제한은 `{"error": "rate_limited", "reason": "daily"}`(`daily`·`minute`, 추천은 `global`도) |
| 503 | 외부 API 장애로 결과를 만들 수 없음 | `{"error": "upstream_unavailable"}` |
| 404 | 피드백·클릭 대상 추천·도서가 없음, 회원 데이터가 없거나 본인 것이 아님 | `{"error": "not_found"}` |
| 409 | 같은 책에 피드백을 이미 보냄 | `{"error": "already_submitted"}` |
| 401 | 로그인 토큰이 없거나 잘못됨(`WWW-Authenticate: Bearer`) | `{"error": "unauthorized"}` |
| 401 | `/api/v1/kids/*`에 App Check 토큰이 없거나 잘못됨, `enforce` 모드만 | `{"error": "app_check_required"}` |
| 401 | 웹 카카오 로그인: 카카오가 코드를 거절했거나 ID 토큰 검증 실패 | `{"error": "kakao_login_failed"}` |
| 403 | 웹 카카오 로그인: 정지된 회원 | `{"error": "account_disabled"}` |
| 403 | 탈퇴 유예 중인 회원(복구 API만 허용) | `{"error": "account_deleted"}` |
| 401 | 탈퇴 요청의 로그인이 5분보다 오래됨, 다시 로그인 필요 | `{"error": "reauth_required"}` |
| 403 | 전환기 Supabase 토큰으로 탈퇴 요청 | `{"error": "firebase_login_required"}` |
| 403 | 키즈 경로를 허용되지 않은 앱이 호출, `enforce` 모드만 | `{"error": "app_not_allowed"}` |
| 503 | 키즈 Cloud SQL API를 아직 켜지 않음(`KIDS_CLOUDSQL_ENABLED`) | `{"error": "upstream_unavailable"}` |

- **필드 표기**: JSON 필드는 camelCase다. 백엔드 스키마는 공통 베이스 모델(`alias_generator=to_camel`, `populate_by_name=True`)을 상속하고, 응답은 항상 `response_model`로 돌려준다(dict를 직접 반환하면 snake\_case가 섞임). 값(`invalid_input`, `loan_order` 등)과 쿼리 파라미터(`region`)는 그대로 쓴다
- 입력 검증은 서버에서도 하고, IP 기준 요청 제한을 둔다(IP·사용자 식별자는 저장하지 않음). 피드백·클릭은 IP 하나당 1분에 합쳐서 60회까지 받는다
- **추천 호출 제한**(비로그인, #55): IP와 세션마다 하루 10회와 1분에 3회, 서비스 전체 하루 1,000회. 하루는 한국 시간 자정에 초기화하고, 입력 검증을 통과한 요청만 센다
  - 웹은 브라우저마다 익명 ID(UUID 등, `[A-Za-z0-9_-]` 8~64자)를 만들어 `X-Session-Id` 헤더로 보낸다. 제한에만 쓰고 저장하지 않는다. 없어도 IP로 제한한다
  - 429 본문의 `reason`으로 안내 문구를 고른다. `Retry-After` 헤더(초)도 함께 온다

    | `reason` | 뜻 | 안내 예 |
    | --- | --- | --- |
    | `minute` | 1분에 3회 초과 | "잠시 후 다시 시도해 주세요" |
    | `daily` | 사용자 하루 10회 초과 | "오늘 추천을 모두 사용했어요. 내일 다시 이용해 주세요" |
    | `global` | 서비스 전체 하루 한도 초과 | "오늘은 추천 요청이 많아 마감됐어요. 내일 다시 이용해 주세요" |
- **사용자 IP**: 브라우저가 백엔드를 직접 호출한다(`https://api.bookok.kr`, 로드밸런서 경유. 2026-12-22부터 `run.app` 직접 호출은 막혔다. CORS 허용 출처는 `CORS_ORIGINS`). 서버는 `X-Forwarded-For`에서 앞단 프록시가 덧붙인 오른쪽 `TRUSTED_PROXY_HOPS`번째 값을 사용자 IP로 쓴다(Cloud Run 직접 1, 로드밸런서 경유 2). 클라이언트가 넣은 왼쪽 값은 믿지 않는다
- 일부 장애는 오류 대신 200으로 돌려주고 필드로 알린다(`concernApplied`, `status: unavailable`)
