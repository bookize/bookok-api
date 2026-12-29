# 운영

GCP 프로젝트 `bookok-491905`, 리전 `asia-northeast3`(서울). 배포한 버전, 켜 둔 기능, 남은 할 일은 여기에 적지 않는다. 지금 값은 명령으로 보고, 진행 상황은 이슈에서 본다(키즈 출시는 #113).

```bash
gcloud run services describe bookok-api --project=bookok-491905 --region=asia-northeast3
```

## 구성

```
클라이언트 ─▶ api.bookok.kr ─▶ 로드밸런서(34.160.202.51) ─▶ Cloud Run bookok-api
                                                              ├─▶ Cloud SQL bookok-prod-db (회원·성인·키즈)
                                                              ├─▶ Neon Postgres (웹 추천·피드백·클릭)
                                                              └─▶ Cloud Storage (키즈 커뮤니티 이미지)
Cloud Scheduler 04:00 KST ─▶ 작업 bookok-api-purge            (90일 삭제)
Cloud Scheduler 04:30 KST ─▶ 작업 bookok-api-delete-accounts  (탈퇴 삭제)
```

| 리소스 | 이름 | 알아 둘 것 |
|---|---|---|
| Cloud Run 서비스 | `bookok-api` | 인스턴스 최소·최대 1. 호출 제한이 메모리 기반이라 늘리지 않는다(#54). 로드밸런서로만 들어올 수 있고 `run.app` 직접 호출은 404 |
| Cloud Run 작업 | `bookok-api-migrate` | 코어 DB `alembic upgrade head`. 웹 DB는 다루지 않는다 |
| Cloud Run 작업 | `bookok-api-purge` | `WEB_DATABASE_URL` 필수 |
| Cloud Run 작업 | `bookok-api-delete-accounts` | 서비스 계정 `account-deleter`. 재시도 0회(다음 날 다시 돈다). 하나라도 실패하면 종료 코드 1 |
| Cloud SQL | `bookok-prod-db` | PostgreSQL 17, `db-f1-micro`(최대 연결 25), 단일 존, 백업 14개(03:00 KST), 시점 복구 7일, 삭제 방지. 연결이 자주 20개 근처거나 CPU가 계속 높거나 인스턴스를 늘릴 때 사양을 올린다 |
| 로드밸런서 | `bookok-api-https`부터 `bookok-api-neg`까지 | 443만. 월 약 $18 |
| 고정 IP | `bookok-api-ip` | 지우면 DNS도 고쳐야 한다 |
| 인증서 | `bookok-api-cert` | Google 관리형, 자동 갱신 |
| DNS | Cloudflare `api` A 레코드 | **DNS only**. 프록시(주황 구름)를 켜면 인증서 갱신과 IP 판별이 깨진다 |
| 버킷 | `bookok-kids-community-bookok-491905` | 공개 접근 차단. `api-gateway`에 `objectCreator`·`objectViewer`만. 지우기 권한은 주지 않는다 |
| 버킷 | `bookok-db-transfer-bookok-491905` | DB 덤프를 옮길 때만. `final/`은 30일 뒤 자동 삭제 |
| 서비스 계정 | `api-gateway` | API 서비스와 90일 삭제의 실행 계정(이름은 옛 서비스의 것). **지우면 서비스가 멈춘다** |
| 서비스 계정 | `purge-scheduler` | 스케줄러가 두 작업을 실행하는 권한만 |

`bookize/bookok`의 `Deploy API` 워크플로는 같은 서비스 이름으로 배포해 이 서비스를 덮어쓴다. **꺼 둔 채로 둔다.**

## 설정

뜻과 기본값은 `app/core/config.py`와 `.env.example`에 있다. 여기에는 운영에서만 문제가 되는 것을 적는다.

시크릿은 Secret Manager에서 연결한다. 환경변수와 이름이 다른 것이 있다.

| 환경변수 | 시크릿 |
|---|---|
| `DATABASE_URL` | `DATABASE_URL_PROD`(시크릿 `DATABASE_URL`은 지운 옛 인스턴스의 것이고 비활성) |
| `YES24_KEY` | `YES24_API_KEY` |
| `DATA4LIBRARY_KEY` | `LIBRARY_API_KEY` |
| `AI_API_KEY` | `OPENAI_API_KEY` |

| 환경변수 | 주의 |
|---|---|
| `WEB_DATABASE_URL` | 없으면 서비스가 시작하지 않는다 |
| `CORS_ORIGINS` | 브라우저와 앱의 WebView가 직접 부르는 출처. 성인 앱은 `https://app.bookok.kr`, `capacitor://localhost`(iOS), `https://localhost`(Android)가 필요하다 |
| `KIDS_CLOUDSQL_ENABLED` | 끄면 자녀 조회·수정을 뺀 키즈 API가 503이 된다. 배포 없이 키즈 API를 멈추는 스위치다 |
| `KIDS_LITERACY_SESSION_SECRET` | 바꾸면 진행 중인 진단(최대 2시간)을 다시 시작해야 한다 |
| `APP_CHECK_MODE_KIDS` | 문제가 생기면 배포 없이 `log`로 되돌린다 |
| `APPLE_*` | 비어 있으면 Apple 회원이 탈퇴할 수 없다(503). `APPLE_REDIRECT_URI`는 Apple 콘솔의 Return URL, 앱의 인가 요청과 같아야 한다 |
| `KAKAO_*` | 비어 있으면 웹 카카오 로그인이 503. 켜려면 API 서비스 계정에 프로젝트의 `roles/firebaseauth.admin`과 자기 자신에 대한 `roles/iam.serviceAccountTokenCreator`가 필요하다 |
| `SUPABASE_DATABASE_URL` | Supavisor **세션 모드**(5432). 트랜잭션 모드(6543)는 준비된 문장이 섞인다 |

웹은 Next.js rewrite로 중계하지 않고 브라우저에서 `https://api.bookok.kr`을 직접 부른다. 중계하면 모든 웹 사용자가 Vercel 서버의 IP 몇 개로 묶여 호출 제한을 나눠 쓴다.

## 배포

```bash
TAG=$(git rev-parse --short HEAD)-<설명>
IMG=asia-northeast3-docker.pkg.dev/bookok-491905/bookok/api:$TAG
docker buildx build --platform linux/amd64 -t $IMG --push .
```

스키마가 바뀌었으면 서비스보다 먼저 적용한다. 새 코드가 새 컬럼을 쓰기 때문이다.

```bash
# 코어 DB
gcloud run jobs update bookok-api-migrate --region asia-northeast3 --image $IMG
gcloud run jobs execute bookok-api-migrate --region asia-northeast3 --wait
# 웹 DB (WEB_DATABASE_URL이 운영을 가리켜야 한다. 이미지에는 migrations_web이 없어 로컬에서 실행한다)
uv run alembic -n alembic_web upgrade head
```

서비스와 두 작업은 같은 이미지를 쓴다. 작업을 빼먹으면 삭제 규칙이 옛 코드로 돈다.

```bash
gcloud run deploy bookok-api --region asia-northeast3 --image $IMG
gcloud run jobs update bookok-api-purge --region asia-northeast3 --image $IMG
gcloud run jobs update bookok-api-delete-accounts --region asia-northeast3 --image $IMG
```

배포 뒤 `/health`, 추천 한 번, 로그의 5xx를 본다. 회원 기능은 테스트 계정으로만 확인한다.

## 되돌리기

```bash
gcloud run services update-traffic bookok-api --region asia-northeast3 --to-revisions=<이전 리비전>=100
```

- 트래픽만 옮기면 서비스 템플릿은 새 설정 그대로다. 환경변수를 바꾼 배포였다면 템플릿도 되돌려야 다음 배포에 다시 들어가지 않는다
- 마이그레이션은 더하기만 하도록 쓴다. 그래야 이전 리비전이 새 스키마에서도 돈다
- 데이터를 잃었으면 시점 복구로 새 인스턴스를 만들어 확인한다. 운영 인스턴스에 바로 덮어쓰지 않는다

  ```bash
  gcloud sql instances clone bookok-prod-db <새 이름> --project=bookok-491905 --point-in-time=<UTC 시각>
  ```

## 삭제·이관 작업

실제 DB와 계정을 바꾼다. 삭제 작업은 여러 번 실행해도 결과가 같다.

| 작업 | 언제 | Claude Code |
|---|---|---|
| `jobs.purge`, `jobs.delete_accounts` | Cloud Scheduler가 매일. 로컬에서 실행하지 않는다 | 로컬 실행 거부, `gcloud run jobs execute`는 매번 확인 |
| `jobs.purge_emails` | 앱 출시 안내를 보낸 뒤 한 번. `--before`로 시각을 정한다 | 매번 확인 |
| `jobs.import_kids_firebase` | [전환기](#전환기-supabase)에 필요할 때 | 매번 확인 |
| `jobs.migrate_kids` | 끝났다 | 거부 |

규칙은 `.claude/settings.json`에 있다. 명령어 글자만 보고 실수를 막는 것이라, 실제 보호는 GCP 권한으로 한다.

## 사용자 IP 판별

`TRUSTED_PROXY_HOPS=2`와 ingress `internal-and-cloud-load-balancing`은 한 쌍이다.

- 값이 실제 경로보다 작으면 모든 사용자가 로드밸런서 주소 하나로 세어져 곧바로 429가 난다. 크면 클라이언트가 넣은 가짜 `X-Forwarded-For`를 믿는다
- 앞에 프록시를 더하거나 로드밸런서를 바꾸면 함께 바꾼다
- 키즈 앱은 설치본에 `api.bookok.kr`이 들어 있어 주소를 되돌릴 수 없다. `TRUSTED_PROXY_HOPS=1`로 되돌리지 않는다. `run.app`을 잠시 열어야 하면 `--ingress all`만 바꾸고 짧게 쓴다. 그동안은 호출 제한을 피할 수 있다

경로를 바꾼 뒤에는 아래로 확인한다. 잘못된 ISBN이라 외부 API를 부르지 않는다.

```bash
U=https://api.bookok.kr/api/v1/books/abc
for i in $(seq 61); do curl -s -o /dev/null -w '%{http_code}\n' ${U}; done | sort | uniq -c  # 400 60개, 429 1개
curl -s -o /dev/null -w '%{http_code}\n' -H 'X-Forwarded-For: 203.0.113.7' ${U}             # 429여야 한다
```

그 1분 안에 다른 회선(휴대폰 데이터)에서는 400이어야 한다. 429면 값이 너무 작다.

## 개인정보와 로그

- 앱 로그에 IP, 고민 원문, 회원·자녀 정보와 회원 id를 남기지 않는다
- Cloud Run과 로드밸런서의 요청 로그에는 IP가 담겨 `_Default` 싱크에서 제외한다(`no-client-ip-run-requests`, `no-client-ip-lb-requests`). 이 필터를 지우지 않는다. 요청 수와 상태 코드는 지표로 본다
- 삭제 작업은 건수와 오류 종류만 남긴다

## 모니터링

| 알림 | 기준 |
|---|---|
| `bookok-api 업타임 실패` | `https://api.bookok.kr/health`를 5분마다 |
| `bookok-api 5xx (503 제외)` | 5분에 3건 초과 |
| `bookok-api 503 지속` | 10분에 20건 초과. 정보나루가 느릴 때의 짧은 503은 정상 범위다 |
| `bookok-api 작업 실패 (90일 삭제·탈퇴 삭제)` | 실행이 실패로 끝남. 탈퇴 삭제의 실패 항목은 다음 날 다시 시도한다 |

이메일 채널 `bookok-api 알림`으로 간다. LLM 비용은 추천의 하루 전체 한도(`app/modules/web/recommendations/quota.py`)와 OpenAI 대시보드의 프로젝트 한도로 막는다.

## DB 역할 전환

`DB_ROLE_SWITCH`를 켜는 순서다. 왜 필요한지는 [design.md](design.md#본인-데이터). 준비 없이 켜면 모든 쿼리가 실패한다. 다른 전환과 같은 날 하지 않는다.

1. 코어 마이그레이션을 `0014`까지 적용한다. 역할 네 개와 권한, RLS가 생긴다. 서버 동작은 바뀌지 않는다
2. 앱 로그인 사용자를 만든다. `gcloud sql users create`로 만들면 `cloudsqlsuperuser` 멤버가 되므로, 테이블 주인(`bookok_app`)으로 SQL을 실행한다. 만들기만 해서는 바뀌는 것이 없다

   ```sql
   CREATE ROLE bookok_api LOGIN NOINHERIT PASSWORD '<Secret Manager에 둘 값>';
   GRANT api_core, api_kids, api_kids_admin, api_purge TO bookok_api;
   GRANT CONNECT ON DATABASE bookok TO bookok_api;
   ```

3. 새 시크릿(예: `DATABASE_URL_APP`)에 `bookok_api` 접속 주소를 넣는다. 서비스와 두 삭제 작업에 이 시크릿과 `DB_ROLE_SWITCH=true`를 **한 리비전으로 함께** 적용한다. `bookok-api-migrate`는 테이블 주인 접속을 계속 쓴다
4. 로그인·성인 기록·키즈 API를 테스트 계정으로 부르고, 로그에 권한 오류(SQLSTATE 42501)가 없는지 본다. 문제가 있으면 이전 리비전으로 되돌린다. DB는 되돌릴 것이 없다

## 전환기 Supabase

키즈 앱이 옛 Supabase에서 옮겨 오는 동안만 필요하다. 옛 앱을 막고 Supabase를 지우면 이 장과 관련 코드(`app/modules/kids/supabase.py`, `app/integrations/supabase/`, `jobs/migrate_kids/`, `jobs/import_kids_firebase/`)도 지운다(#52, #113).

- 옛 앱이 Supabase를 쓰는 동안 그쪽 스키마·RLS·역할·설정을 바꾸지 않는다
- **데이터 이관(`jobs.migrate_kids`)은 끝났다. 다시 실행하지 않는다.** 대상에 자녀가 있으면 스크립트가 거부한다. 이관 뒤 옛 앱에 생긴 기록은 비교해서 손으로 옮긴다
- **회원 가져오기(`jobs.import_kids_firebase`)는 다시 실행할 수 있다.** 새 덤프로 실행하면 이미 있는 uid는 건너뛰고 새 회원만 넣는다. 먼저 `--apply` 없이 건수를 보고, `--apply --production`으로 넣는다. 토큰은 `FIREBASE_ADMIN_ACCESS_TOKEN=$(gcloud auth print-access-token)`으로 준다
- 리허설 테넌트(`--apply --tenant <id>`)와 덤프 파일에는 실제 회원 이메일이 들어 있다. 끝나면 지운다
- 탈퇴 삭제는 옛 회원의 Supabase 계정도 Auth Admin API로 지운다. 연쇄 삭제가 아닌 외래 키가 남아 있으면 실패하고 목록에 남아 알림이 온다. `SUPABASE_SERVICE_ROLE_KEY`가 없어도 마찬가지다
