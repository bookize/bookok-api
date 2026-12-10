# 운영 (GCP)

1단계 웹 MVP의 운영 구성(#55). 프로젝트 `bookok-491905`, 리전 `asia-northeast3`(서울).

## 구성

```
브라우저(bookok.kr) ──HTTPS──▶ api.bookok.kr
                              글로벌 외부 HTTPS 로드밸런서(고정 IP bookok-api-ip)
                              ▶ 서버리스 NEG ▶ Cloud Run bookok-api ──▶ Cloud SQL bookok-dev-db
Cloud Scheduler(매일 04:00 KST) ▶ Cloud Run Job bookok-api-purge(90일 삭제)
```

| 리소스 | 이름 | 비고 |
|---|---|---|
| Cloud Run 서비스 | `bookok-api` | 인스턴스 최소·최대 1(호출 제한이 메모리 기반, #54). ingress는 로드밸런서만 |
| Cloud Run 작업 | `bookok-api-purge` | 같은 이미지, `python -m jobs.purge` |
| Cloud Run 작업 | `bookok-api-migrate` | 같은 이미지, `alembic upgrade head` |
| Cloud Scheduler | `bookok-api-purge-daily` | `0 4 * * *` Asia/Seoul, 서비스 계정 `purge-scheduler`(작업 실행 권한만) |
| 로드밸런서 | `bookok-api-https`(443), `bookok-api-http`(80 → 443 리다이렉트) | 백엔드 `bookok-api-backend`(요청 로그 끔), 인증서 `bookok-api-cert`(Google 관리형) |
| DNS | Cloudflare `api` A 레코드 → `bookok-api-ip` | **DNS only**(프록시 끔). 켜면 인증서 갱신과 사용자 IP 판별이 깨진다 |
| 이미지 | `asia-northeast3-docker.pkg.dev/bookok-491905/bookok/api:<커밋>-<설명>` | 저장소 루트 `Dockerfile` |

## 환경변수

시크릿은 Secret Manager에서 연결한다(`DATABASE_URL`, `YES24_KEY`←`YES24_API_KEY`, `DATA4LIBRARY_KEY`←`LIBRARY_API_KEY`, `AI_API_KEY`←`OPENAI_API_KEY`).

| 이름 | 운영 값 | 뜻 |
|---|---|---|
| `TRUSTED_PROXY_HOPS` | `2` | `X-Forwarded-For`에서 믿을 프록시 수. 로드밸런서 경유는 2(`<사용자>, <로드밸런서>`). `run.app` 직접이면 1 |
| `CORS_ORIGINS` | `["https://bookok.kr"]` | 브라우저가 직접 호출하는 웹 출처 |

`TRUSTED_PROXY_HOPS`가 실제 경로와 다르면 모든 사용자가 같은 IP로 세어지거나(값이 너무 큼) 위조 IP를 믿게 된다(값이 너무 작음). 로드밸런서를 바꾸거나 앞에 프록시(Cloudflare 등)를 더하면 함께 바꾼다.

## 배포

```bash
TAG=$(git rev-parse --short HEAD)-<설명>
IMG=asia-northeast3-docker.pkg.dev/bookok-491905/bookok/api:$TAG
docker buildx build --platform linux/amd64 -t $IMG --push .
gcloud run deploy bookok-api --region asia-northeast3 --image $IMG
gcloud run jobs update bookok-api-purge --region asia-northeast3 --image $IMG
# 스키마가 바뀌면
gcloud run jobs update bookok-api-migrate --region asia-northeast3 --image $IMG
gcloud run jobs execute bookok-api-migrate --region asia-northeast3 --wait
```

되돌리기: `gcloud run services update-traffic bookok-api --region asia-northeast3 --to-revisions=<이전 리비전>=100`

`bookize/bookok`의 `Deploy API` 워크플로는 같은 서비스 이름으로 배포해 이 서비스를 덮어쓰므로 꺼 두었다(#55). 다시 켜지 않는다.

## 개인정보와 로그

- 앱 로그에는 IP와 고민 원문을 남기지 않는다(`app/core/logging.py`, `--no-access-log`)
- Cloud Run 요청 로그와 로드밸런서 요청 로그에는 사용자 IP가 담기므로 `_Default` 싱크에서 제외한다(제외 필터 `no-client-ip-run-requests`, `no-client-ip-lb-requests`). 요청 수·상태 코드는 Cloud Run 지표로 본다
- 90일 삭제 결과는 작업 로그에 행 수만 남는다(`purge done concerns=… reasons=…`)

## 모니터링

| 항목 | 기준 |
|---|---|
| 업타임 체크 | `https://api.bookok.kr/health` |
| 알림 `bookok-api 5xx (503 제외)` | 503이 아닌 5xx가 5분에 3건 초과 |
| 알림 `bookok-api 503 지속` | 503이 10분에 20건 초과. 정보나루 지연으로 캐시가 빌 때의 503은 정상 범위라 잠깐은 알리지 않는다 |

알림은 이메일 알림 채널 `bookok-api 알림`으로 간다. 받는 주소는 Monitoring > Alerting > Notification channels에서 바꾼다.

## 비용 상한

- 추천 호출은 서비스 전체 하루 1,000회로 막는다(`app/features/recommendations/quota.py`)
- OpenAI 사용 한도는 OpenAI 대시보드(프로젝트 Limits)에서 정한다
