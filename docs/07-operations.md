# 운영 (GCP)

1단계 웹 MVP의 운영 구성(#55). 프로젝트 `bookok-491905`, 리전 `asia-northeast3`(서울).

## 구성

```
클라이언트 ──HTTPS──▶ https://api.bookok.kr ─▶ 외부 애플리케이션 부하 분산기(34.160.202.51) ─▶ 서버리스 NEG
                      Cloud Run bookok-api ──▶ Cloud SQL bookok-prod-db (공통·성인·키즈)
                                           └──▶ Neon Postgres (웹 추천·피드백·클릭, WEB_DATABASE_URL)
Cloud Scheduler(매일 04:00 KST) ▶ Cloud Run Job bookok-api-purge(90일 삭제, WEB_DATABASE_URL 필수)
Cloud Scheduler(매일 04:30 KST) ▶ Cloud Run Job bookok-api-delete-accounts(탈퇴 삭제, #48)
```

`api.bookok.kr`(PM 기준서 2026-12-10의 도메인)은 키즈 앱이 이 API를 호출하기 전(#50)에 연결한다. 서울 리전은 Cloud Run 도메인 매핑을 지원하지 않아 로드밸런서(월 약 $18)가 필요하므로, 그전까지는 웹(#49)도 `run.app` 주소를 직접 호출한다(2026-12-10 결정). 앱에 넣은 주소는 바꾸려면 스토어 배포가 필요하니 앱은 처음부터 `api.bookok.kr`을 쓴다(아래 "api.bookok.kr 연결" 참고).

2026-12-21 PM 비용 승인(월 약 $18~20, #50) 뒤 로드밸런서를 만들고 `api.bookok.kr`을 연결했다(아래 절차 1~3). 2026-12-22 웹(`bookok-web`)의 호출 주소를 `api.bookok.kr`로 바꿔 배포하고 곧바로 4단계(`TRUSTED_PROXY_HOPS=2`, ingress 로드밸런서만 허용)를 적용했다. 이제 `run.app` 주소는 외부에서 부를 수 없다(404).

| 리소스 | 이름 | 비고 |
|---|---|---|
| Cloud SQL | `bookok-prod-db` | PostgreSQL 17, `db-f1-micro`, 단일 존, 자동 백업 14개(03:00 KST), PITR 7일, 삭제 방지(#51, 2026-12-14 전환). 콘솔의 "자동 장애 조치 없음"·"다른 지역 복제 없음" 권장은 비용(HA는 DB 비용 약 2배) 때문에 출시 뒤 사용량을 보고 다시 정한다. 옛 인스턴스 `bookok-dev-db`는 2026-12-21 삭제(#87) |
| Cloud Run 서비스 | `bookok-api` | 인스턴스 최소·최대 1(호출 제한이 메모리 기반, #54). ingress `internal-and-cloud-load-balancing`(로드밸런서만 허용, 2026-12-22). `run.app` 직접 호출은 404 |
| 고정 IP | `bookok-api-ip` | 전역 IPv4 `34.160.202.51`(2026-12-21, #50). Cloudflare `api` A 레코드(DNS only)가 가리킨다. 지우면 IP가 바뀌어 DNS도 고쳐야 한다 |
| 로드밸런서 | `bookok-api-neg` → `bookok-api-backend` → `bookok-api-urlmap` → `bookok-api-https-proxy` → `bookok-api-https` | 전역 외부 애플리케이션 부하 분산기(`EXTERNAL_MANAGED`). 서버리스 NEG(`asia-northeast3`, `bookok-api`), 백엔드 로깅 끔, 443만(HTTP 80 없음). 전달 규칙이 있는 동안 월 약 $18 과금 |
| 인증서 | `bookok-api-cert` | Google 관리형, `api.bookok.kr`. 자동 갱신은 DNS가 이 IP를 가리키고 프록시(주황 구름)가 꺼져 있어야 된다 |
| Cloud Run 작업 | `bookok-api-purge` | 같은 이미지, `python -m jobs.purge` (`WEB_DATABASE_URL` 필수. 코어 DB의 웹 테이블은 `0012`로 지워져 웹 DB만 90일 정리한다) |
| Cloud Run 작업 | `bookok-api-migrate` | 같은 이미지, `alembic upgrade head` (코어/키즈 Cloud SQL). 웹 Neon DB 스키마는 `uv run alembic -n alembic_web upgrade head` |
| Cloud Run 작업 | `bookok-api-delete-accounts` | 같은 이미지, `python -m jobs.delete_accounts`(#48, 2026-12-15 생성). 서비스 계정 `account-deleter`(Cloud SQL 접속, `roles/firebaseauth.admin`, 시크릿 `DATABASE_URL_PROD`·`SUPABASE_SERVICE_ROLE_KEY` 읽기만). 설정은 `FIREBASE_PROJECT_ID`, `SUPABASE_URL`, `DATABASE_URL`←`DATABASE_URL_PROD`, `SUPABASE_SERVICE_ROLE_KEY`. 재시도 0회(다음 날 다시 돈다). 실패가 있으면 종료 코드 1 |
| Cloud Scheduler | `bookok-api-purge-daily` | `0 4 * * *` Asia/Seoul, 서비스 계정 `purge-scheduler`(작업 실행 권한만) |
| Cloud Scheduler | `bookok-api-delete-accounts-daily` | `30 4 * * *` Asia/Seoul, 같은 `purge-scheduler`(이 작업의 `roles/run.invoker`만) |
| Cloud Storage | `bookok-db-transfer-bookok-491905` | DB 덤프를 옮길 때만 쓴다. `final/` 아래는 30일 뒤 자동 삭제(수명 주기 규칙, 삭제 후 7일 복구 가능). 지금은 옛 `bookok-dev-db` 최종 내보내기 하나(2026-12-21) |
| Cloud Storage | `bookok-kids-community-bookok-491905` | 키즈 커뮤니티 이미지(#50 7번, 2026-12-22 생성). 서울 리전, 공개 접근 차단, 균일 버킷 수준 액세스. `api-gateway`에 `roles/storage.objectCreator`·`roles/storage.objectViewer`만. 이미지는 서버가 전달한다(아래 "키즈 커뮤니티 이미지 버킷") |
| 서비스 계정 | `api-gateway` | `bookok-api` 서비스와 `bookok-api-purge`의 실행 계정(옛 Hono 때 만든 이름). **지우면 서비스가 멈춘다** |
| 이미지 | `asia-northeast3-docker.pkg.dev/bookok-491905/bookok/api:<커밋>-<설명>` | 저장소 루트 `Dockerfile` |

## 환경변수

시크릿은 Secret Manager에서 연결한다(`DATABASE_URL`←`DATABASE_URL_PROD`, `WEB_DATABASE_URL`, `YES24_KEY`←`YES24_API_KEY`, `DATA4LIBRARY_KEY`←`LIBRARY_API_KEY`, `AI_API_KEY`←`OPENAI_API_KEY`).

| 이름 | 운영 값 | 뜻 |
|---|---|---|
| `WEB_DATABASE_URL` | Secret Manager | 웹(`bookok-web`, `app/modules/web/`) 전용 Neon Postgres 접속 주소. **필수**: 코어 DB로 폴백하지 않으며, `bookok-api`(전체 앱)와 웹 전용 앱은 이 값이 없으면 시작하지 않는다. 웹 스키마(`migrations_web`)는 코어 DB에 없어 폴백하면 추천 저장이 조용히 실패하기 때문이다. `jobs/purge.py`와 `alembic -n alembic_web`도 이 값을 사용하며 `DB_ROLE_SWITCH`는 적용하지 않는다 |
| `TRUSTED_PROXY_HOPS` | `2` (2026-12-22, 로드밸런서 경유) | `X-Forwarded-For`에서 믿을 프록시 수. `run.app` 직접은 1(Cloud Run 앞단이 사용자 IP를 맨 오른쪽에 붙인다). 로드밸런서 경유는 2(`<사용자>, <로드밸런서>`) |
| `CORS_ORIGINS` | `["https://bookok.kr"]` | 브라우저가 직접 호출하는 웹 출처. 성인 앱(Next.js 웹 + Capacitor WebView)이 `bookok-api`를 직접 부르게 되면(#56) 옛 Hono의 기본값인 `https://app.bookok.kr`, `capacitor://localhost`(iOS), `https://localhost`(Android)도 필요하다. WebView도 브라우저처럼 CORS를 적용한다. 허용 메서드는 `GET`·`POST`·`PATCH`·`DELETE` |
| `FIREBASE_PROJECT_ID` | `bookok-491905` | Firebase ID 토큰의 aud·iss 검증(#48). 비우면 로그인 API가 모두 401 |
| `SUPABASE_URL` | `https://<키즈 Supabase 프로젝트>.supabase.co` | 전환기 Supabase 토큰의 iss 검증(#48, #53까지) |
| `DB_ROLE_SWITCH` | `false` | 트랜잭션마다 DB 역할(`api_core`·`api_kids`)과 RLS 회원 id를 건다. 켜는 순서는 `09-shared-backend.md` 8장. 준비 전에 켜면 모든 쿼리가 실패한다 |
| `SUPABASE_JWT_SECRET` | Secret Manager | 전환기 Supabase 토큰의 HS256 서명 키. 코드·문서에 값을 적지 않는다 |
| `KIDS_SUPABASE_ENABLED` | `false` | 전환기 `/api/v1/kids/*`(구 `/api/kids/*`)가 Supabase에 연결한다(#52까지). 꺼져 있으면 연결하지 않고 503. 켜는 순서는 `09-shared-backend.md` 5장 |
| `SUPABASE_DATABASE_URL` | Secret Manager | Supabase Postgres의 Supavisor **세션 모드**(포트 5432) 주소, `postgres` 사용자. `KIDS_SUPABASE_ENABLED`를 켤 때만 필요 |
| `KIDS_LITERACY_SESSION_SECRET` | Secret Manager | 문해력 진단 세션 토큰의 HMAC 서명 키(32바이트 이상 임의 값, #50). 비어 있으면 문해력 진단 API는 503. 바꾸면 진행 중인 진단 세션(최대 2시간)은 다시 시작해야 한다. 코드·문서에 값을 적지 않는다 |
| `KIDS_COMMUNITY_BUCKET` | `bookok-kids-community-bookok-491905` | 키즈 커뮤니티 이미지 버킷 이름(#50). 비어 있으면 이미지 올리기·보기는 503(글·댓글은 동작). `KIDS_CLOUDSQL_ENABLED`를 켤 때 함께 넣는다 |
| `APP_CHECK_MODE_KIDS` | `off` | `/api/v1/kids/*`(구 `/api/kids/*`)의 App Check: `off`·`log`·`enforce`. `enforce`는 키즈 앱 강제 업데이트 뒤(#50) |
| `FIREBASE_PROJECT_NUMBER` | 프로젝트 번호(숫자) | App Check 토큰의 aud·iss 검증. Firebase 콘솔 프로젝트 설정에서 확인. 비우면 App Check 토큰은 모두 무효 |
| `APPLE_TEAM_ID`, `APPLE_KEY_ID` | Apple Developer 값 | 탈퇴할 때 Sign in with Apple 토큰 해지용 client secret 서명(#48). 비어 있으면 Apple 회원의 탈퇴는 503 |
| `APPLE_PRIVATE_KEY` | Secret Manager | Sign in with Apple 키(`.p8`) 내용. 코드·문서에 값을 적지 않는다 |
| `SUPABASE_SERVICE_ROLE_KEY` | Secret Manager | 탈퇴 삭제 작업이 이관 회원의 Supabase 계정을 지울 때만 쓴다(#52까지). 비어 있으면 그 삭제는 목록에 남고 작업이 실패로 끝난다 |
| `APPLE_CLIENT_IDS` | `{}` | 앱 종류 → Apple client_id(JSON). 앱은 번들 ID, 웹 로그인(키즈 Android 포함, `app=web`)은 Services ID. 예: `{"kids": "<번들 ID>", "web": "<Services ID>"}` |
| `APPLE_REDIRECT_URI` | `https://api.bookok.kr/api/v1/auth/apple/callback` | 웹 로그인에서 받은 code를 교환할 때 보내는 주소. Apple 콘솔의 Return URL, 앱의 인가 요청과 같아야 한다 |
| `APP_CHECK_APP_IDS` | `{}` | Firebase 앱 ID → `kids`·`adult`·`web` 대응(JSON). 예: `{"1:123:ios:abc": "kids"}` |

`TRUSTED_PROXY_HOPS`가 실제 경로와 다르면 모든 사용자가 같은 IP로 세어지거나(값이 너무 작음, 로드밸런서 주소를 쓴다) 위조 IP를 믿게 된다(값이 너무 큼, 클라이언트가 넣은 왼쪽 값을 쓴다). 로드밸런서를 바꾸거나 앞에 프록시(Cloudflare 등)를 더하면 함께 바꾼다.

## 배포

```bash
TAG=$(git rev-parse --short HEAD)-<설명>
IMG=asia-northeast3-docker.pkg.dev/bookok-491905/bookok/api:$TAG
docker buildx build --platform linux/amd64 -t $IMG --push .
# 웹(Neon) 스키마가 바뀌었으면 배포 전에 먼저 (WEB_DATABASE_URL 필요). 새 코드가 새 테이블·컬럼을 쓰기 때문이다
uv run alembic -n alembic_web upgrade head
gcloud run deploy bookok-api --region asia-northeast3 --image $IMG
gcloud run jobs update bookok-api-purge --region asia-northeast3 --image $IMG
gcloud run jobs update bookok-api-delete-accounts --region asia-northeast3 --image $IMG
# 스키마가 바뀌면
gcloud run jobs update bookok-api-migrate --region asia-northeast3 --image $IMG
gcloud run jobs execute bookok-api-migrate --region asia-northeast3 --wait
```

되돌리기: `gcloud run services update-traffic bookok-api --region asia-northeast3 --to-revisions=<이전 리비전>=100`

### 웹 Neon DB 컷오버 절차 (`WEB_DATABASE_URL`)

기존 Cloud SQL에서 웹 DB(Neon)로 전환할 때 90일 보관 삭제와 전환 직전 `request_id`의 피드백·클릭이 끊기지 않도록 아래 순서로 진행한다.

1. **Neon 스키마 생성**: `WEB_DATABASE_URL`을 대상으로 `uv run alembic -n alembic_web upgrade head`를 실행해 `recommendation_request`·`recommendation_item`·`recommendation_feedback`·`recommendation_click` 4개 테이블을 만든다.
2. **기존 웹 데이터 이관**: Cloud SQL에 있던 최근 90일(또는 전체) `recommendation_*` 4개 테이블 행과 `recommendation_click_click_id_seq` 시퀀스를 Neon으로 복사한다. 이관하지 않고 바로 전환하면 전환 직전 추천 결과(`request_id`)로 들어오는 피드백·클릭이 Neon에서 404가 된다.
3. **환경변수 적용 및 배포**: `bookok-api` 서비스와 `bookok-api-purge` 작업에 `WEB_DATABASE_URL` 시크릿을 연결해 배포한다.
4. **잔여 테이블 정리**: 이관 완료 후에도 Cloud SQL에 `recommendation_*` 테이블이 남아 있는 동안에는 `jobs/purge.py`가 Neon과 Cloud SQL 두 DB의 90일 경과 `concern`·`reason`을 함께 지운다. 이관 검증과 안정화가 끝나면 Cloud SQL에서 웹 4개 테이블을 비우거나 제거한다. **2026-12-21 완료**: 웹 DB는 서버를 나누지 않고 따로 관리하기로 해 마이그레이션 `0012`로 지웠다. 전환 전 기록(12-08~15, 추천 5건)은 확인용이라 옮기지 않았다(제거 후에는 `jobs/purge.py`가 코어 DB를 자동으로 건너뛴다).

`bookize/bookok`의 `Deploy API` 워크플로는 같은 서비스 이름으로 배포해 이 서비스를 덮어쓰므로 꺼 두었다(#55). 다시 켜지 않는다.

## 키즈 커뮤니티 이미지 버킷 (#50 7번)

키즈 앱 2.0.0의 커뮤니티 이미지는 옛 Supabase Storage(`post_images`, 공개 URL) 대신 이 버킷에 둔다. 아이 사진이 올라올 수 있어 공개 URL을 만들지 않고, 글을 볼 수 있는 회원에게만 서버가 전달한다(`GET /api/v1/kids/posts/{id}/image`). 올릴 때 메타데이터(촬영 위치 등)를 지운다. 옛 Storage 파일은 테스트 데이터라 옮기지 않는다(#52).

```bash
P=bookok-491905; R=asia-northeast3
BUCKET=gs://bookok-kids-community-$P
gcloud storage buckets create $BUCKET --project=$P --location=$R \
  --uniform-bucket-level-access --public-access-prevention
SA=api-gateway@$P.iam.gserviceaccount.com
for ROLE in roles/storage.objectCreator roles/storage.objectViewer; do
  gcloud storage buckets add-iam-policy-binding $BUCKET --member=serviceAccount:$SA --role=$ROLE
done
```

- 버킷만 만들면 운영에 영향이 없다(서버가 아직 읽지 않는다). `KIDS_COMMUNITY_BUCKET`은 `KIDS_CLOUDSQL_ENABLED`를 켤 때 함께 넣는다: `gcloud run services update bookok-api --region $R --update-env-vars KIDS_COMMUNITY_BUCKET=bookok-kids-community-$P`
- 서비스 계정에는 지우기 권한을 주지 않는다. 글을 지워도 이미지는 버킷에 남지만(관리자 신고 확인용) 서버가 더는 전달하지 않는다. 탈퇴로 글이 지워진 이미지와 글에 쓰지 않은 이미지를 정리하는 작업은 출시 뒤 따로 정한다
- 확인: 키즈 테스트 계정으로 이미지를 올리고 글을 써서 `imageUrl`이 200인지, `gcloud storage objects describe`로 `posts/<키>`가 있는지 본다. 버킷 주소로 직접 열면 403이어야 한다

## 개인정보와 로그

- 앱 로그에는 IP와 고민 원문을 남기지 않는다(`app/core/logging.py`, `--no-access-log`)
- Cloud Run 요청 로그와 로드밸런서 요청 로그에는 사용자 IP가 담기므로 `_Default` 싱크에서 제외한다(제외 필터 `no-client-ip-run-requests`, `no-client-ip-lb-requests`). 요청 수·상태 코드는 Cloud Run 지표로 본다
- 90일 삭제 결과는 작업 로그에 행 수만 남는다(`purge done concerns=… reasons=…`)
- 탈퇴 삭제 결과도 건수와 오류 종류만 남는다(`account deletion done members=… external_failures=…`). 회원 id·uid는 남기지 않는다

## 모니터링

| 항목 | 기준 |
|---|---|
| 업타임 체크 | `https://api.bookok.kr/health`, 5분마다, 본문에 `"status":"ok"`(`bookok-api-health-api-bookok-kr-HZF-S0vKBBA`, 2026-12-21). 알림 `bookok-api 업타임 실패`가 이 체크를 본다. 옛 `run.app` 체크는 4단계 뒤 지웠다(2026-12-22) |
| 알림 `bookok-api 5xx (503 제외)` | 503이 아닌 5xx가 5분에 3건 초과 |
| 알림 `bookok-api 503 지속` | 503이 10분에 20건 초과. 정보나루 지연으로 캐시가 빌 때의 503은 정상 범위라 잠깐은 알리지 않는다 |
| 알림 `bookok-api 작업 실패 (90일 삭제·탈퇴 삭제)` | `bookok-api-purge`·`bookok-api-delete-accounts` 실행이 실패로 끝남(`run.googleapis.com/job/completed_execution_count`의 `result=failed`). 탈퇴 삭제는 회원이나 외부 계정 삭제가 하나라도 실패하면 실패다. 실패 항목은 다음 날 다시 시도된다 |

알림은 이메일 알림 채널 `bookok-api 알림`으로 간다. 받는 주소는 Monitoring > Alerting > Notification channels에서 바꾼다.

## api.bookok.kr 연결 (키즈 앱 전환 전)

키즈 앱이 이 API를 호출하기 전(#50)에 연결하고, 웹의 호출 주소도 그때 `api.bookok.kr`로 바꾼다. 순서가 어긋나면 IP 판별이 틀어지거나 웹이 끊긴다.

```bash
G() { gcloud compute --project=bookok-491905 "$@"; }
gcloud services enable compute.googleapis.com
G addresses create bookok-api-ip --global --ip-version=IPV4
G network-endpoint-groups create bookok-api-neg --region=asia-northeast3 \
  --network-endpoint-type=serverless --cloud-run-service=bookok-api
G backend-services create bookok-api-backend --global \
  --load-balancing-scheme=EXTERNAL_MANAGED --no-enable-logging
G backend-services add-backend bookok-api-backend --global \
  --network-endpoint-group=bookok-api-neg --network-endpoint-group-region=asia-northeast3
G url-maps create bookok-api-urlmap --default-service=bookok-api-backend
G ssl-certificates create bookok-api-cert --global --domains=api.bookok.kr
G target-https-proxies create bookok-api-https-proxy \
  --url-map=bookok-api-urlmap --ssl-certificates=bookok-api-cert
G forwarding-rules create bookok-api-https --global --load-balancing-scheme=EXTERNAL_MANAGED \
  --address=bookok-api-ip --target-https-proxy=bookok-api-https-proxy --ports=443
```

`TRUSTED_PROXY_HOPS`는 서비스 전체에 값 하나라, 두 경로를 동시에 맞게 셀 수 없다. 값이 1인 동안(1~3) `api.bookok.kr`로 오는 요청은 모두 맨 오른쪽 값인 로드밸런서 주소로 세어져, 그 경로의 사용자 전체가 1분 60회 같은 IP 한도를 나눠 쓴다(`app/core/client_ip.py`). 4에서 값을 2로 바꾸면서 ingress도 막으므로, 그 뒤 `run.app`에 남은 호출자는 잘못 세어지는 대신 끊긴다.

그래서 1~3은 새 리소스를 더하기만 하고 **실제 사용자 트래픽은 보내지 않는다**(`/health` 확인과 업타임 체크만). 호출자의 주소 전환은 4 직전에 몰아서 배포하고 곧바로 4를 적용한다. 순서는 "모든 호출자 전환 준비 → 배포 → 즉시 4"다. 스토어 배포가 필요해 바로 옮길 수 없는 호출자가 있으면 4를 그 호출자가 옮겨질 때까지 미뤄야 하고, 그동안 먼저 옮긴 호출자의 사용자는 로드밸런서 주소 하나로 함께 세어진다. 이 위험을 받아들이지 않으면 다른 호출자의 전환도 함께 미룬다. 키즈 앱 테스트 빌드는 1~3 동안 `api.bookok.kr`을 불러도 되지만, 소수 테스트용일 때만이다.

1~3은 2026-12-21, 4·5는 2026-12-22에 마쳤다(#50). 고정 IP `34.160.202.51`, 인증서 `ACTIVE`(Google Trust Services, 자동 갱신). Cloudflare는 담당자에게 요청해 추가했다. 4 당시 `run.app` 호출자는 웹뿐이었고(성인 앱·스토어 빌드 없음), 5의 확인 결과는 400 60회·429 1회, 위조 헤더 429, `run.app` 404였고, 이 IP가 429인 동안 다른 IP(Cloud Shell)는 400, 직후 이 IP는 다시 429였다. 키즈 앱(새 RN 앱)이 `api.bookok.kr`로 출시되면 `TRUSTED_PROXY_HOPS=1`로 되돌리지 않는다(아래 4의 되돌리기 참고, #108).

1. 위 리소스를 만들고(고정 IP는 `G addresses describe bookok-api-ip --global --format='value(address)'`), Cloudflare(`bookok.kr` 네임서버)에 `api` A 레코드 → 고정 IP를 **DNS only**로 추가한다. 프록시(주황 구름)를 켜면 인증서 발급과 IP 판별이 깨진다. 기존 `@`·`www`·`app` 레코드는 건드리지 않는다
2. `gcloud compute ssl-certificates describe bookok-api-cert --global --format='value(managed.status)'`가 `ACTIVE`가 될 때까지 기다린 뒤(15~60분), `curl https://api.bookok.kr/health`가 응답하는지 본다
3. 업타임 체크를 `https://api.bookok.kr/health`로 옮긴다. 4보다 먼저 해야 `run.app` 체크가 실패해 알림이 가지 않는다. 업타임 체크의 주소(host)는 바꿀 수 없어서, 같은 설정으로 새 체크를 만들고 알림 정책 `bookok-api 업타임 실패`의 조건 `metric.label.check_id`를 새 체크 id로 바꾼다(`gcloud monitoring policies describe`로 JSON을 받아 id만 고친 뒤 `policies update --policy-from-file`). 옛 체크는 4 뒤에 지운다
   ```bash
   P=bookok-491905
   gcloud monitoring uptime create "bookok-api /health (api.bookok.kr)" --project=${P} \
     --resource-type=uptime-url --resource-labels=host=api.bookok.kr,project_id=${P} \
     --protocol=https --port=443 --path=/health --request-method=get --validate-ssl=true \
     --matcher-content='"status":"ok"' --matcher-type=contains-string --period=5 --timeout=10
   ```
4. `run.app`을 부르는 곳(웹의 호출 주소, 성인 앱의 `NEXT_PUBLIC_API_BASE_URL`, 수동 스크립트. 키즈 앱은 처음부터 `api.bookok.kr`을 쓴다)을 `api.bookok.kr`로 바꿔 배포한 **직후** 서비스 설정 두 개를 함께 바꾼다
   ```bash
   gcloud run services update bookok-api --region asia-northeast3 \
     --update-env-vars TRUSTED_PROXY_HOPS=2 --ingress internal-and-cloud-load-balancing
   ```
   ingress를 막지 않으면 `run.app`으로 위조한 `X-Forwarded-For`를 보내 호출 제한을 피할 수 있다. 되돌리기는 상황에 따라 나눈다. 이때 모든 호출자가 이미 로드밸런서를 거치므로 `TRUSTED_PROXY_HOPS=1`만 되돌리면 전체 사용자가 로드밸런서 주소 하나로 세어져 곧바로 429가 난다
   - 빠뜨린 `run.app` 호출자를 잠시 살릴 때: `--ingress all`만 적용하고 `TRUSTED_PROXY_HOPS=2`는 그대로 둔다. 그동안 `run.app` 요청은 `X-Forwarded-For` 값이 하나뿐이라 Cloud Run 앞단 주소 하나로 함께 세어지고, 위조한 `X-Forwarded-For`로 제한을 피할 수 있다. 그 호출자를 옮기는 동안만 짧게 열고 다시 `--ingress internal-and-cloud-load-balancing`으로 막는다
   - `TRUSTED_PROXY_HOPS=1`로 되돌릴 때(웹·성인 앱을 `run.app`으로 되돌리는 경우): 순서는 ① `--ingress all`(HOPS=2 유지) ② 호출자 주소를 `run.app`으로 되돌려 배포 ③ `--update-env-vars TRUSTED_PROXY_HOPS=1`. ①을 먼저 해야 되돌린 호출자가 막히지 않는다. ①~③ 사이 `run.app` 요청은 위 경우처럼 앞단 주소 하나로 세어지고 위조 `X-Forwarded-For`로 제한을 피할 수 있으니 길게 끌지 않는다. ③ 뒤에는 `api.bookok.kr`로 오는 요청이 로드밸런서 주소 하나로 세어진다
   - 키즈 앱이 `api.bookok.kr`로 출시된 뒤에는 설치된 앱을 되돌릴 수 없으므로 `TRUSTED_PROXY_HOPS=1`로 되돌리지 않는다(키즈 앱 사용자 전체가 IP 하나로 묶인다). 문제는 ingress만 잠시 여는 첫 번째 방법이나 로드밸런서를 고쳐서 푼다
5. IP 판별을 확인한다. `/api/v1/books/abc`(잘못된 ISBN이라 외부 API를 부르지 않고 400)는 IP당 1분에 60회까지라 61번째부터 429가 난다
   ```bash
   U=https://api.bookok.kr/api/v1/books/abc
   for i in $(seq 61); do curl -s -o /dev/null -w '%{http_code}\n' ${U}; done | sort | uniq -c  # 400 60, 429 1
   curl -s -o /dev/null -w '%{http_code}\n' -H 'X-Forwarded-For: 203.0.113.7' ${U}             # 429여야 한다
   curl -s -o /dev/null -w '%{http_code}\n' ${U/api.bookok.kr/bookok-api-899136641561.asia-northeast3.run.app}  # 403·404(막힘)
   ```
   위조 헤더로 429가 풀리면 `TRUSTED_PROXY_HOPS`가 너무 크다. 1분 안에 다른 회선(휴대폰 데이터)에서 같은 주소가 400이면 사용자마다 따로 센다는 뜻이다. 다른 회선도 429면 값이 너무 작아 모두가 로드밸런서 주소 하나로 세어진다

웹(`bookok-web`)이 Next.js rewrite로 `/api/*`를 서버에서 중계하면 백엔드에는 사용자 대신 Vercel 서버 주소가 보여, 웹 사용자 전체가 몇 개의 IP로 묶여 호출 제한을 함께 쓴다. 웹은 브라우저에서 `https://api.bookok.kr`을 직접 부르고 `CORS_ORIGINS`에 웹 출처를 넣는다(`03-api-spec.md`, #49).

## 비용 상한

- 추천 호출은 서비스 전체 하루 1,000회로 막는다(`app/modules/web/recommendations/quota.py`)
- OpenAI 사용 한도는 OpenAI 대시보드(프로젝트 Limits)에서 정한다
