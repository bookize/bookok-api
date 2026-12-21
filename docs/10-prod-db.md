# 운영 DB 인스턴스 옮기기 (#51)

`bookok-api`의 운영 DB를 지금 인스턴스 `bookok-dev-db`에서 새 운영 인스턴스 `bookok-prod-db`로 옮기는 절차다. 성인 앱 API 운영 반영(#75)과 키즈 데이터 이관(#52) 전에 한다. 옮길 운영 데이터가 추천 기록 정도라 지금이 가장 싸다(2026-12-14 결정).

> **완료**: 2026-12-14에 전환했고(#51), 일주일 문제가 없어 2026-12-21에 옛 인스턴스 `bookok-dev-db`를 지웠다(#87). 최종 내보내기는 `gs://bookok-db-transfer-bookok-491905/final/bookok-dev-db-20261221.sql.gz`(2027-01-20께 자동 삭제)이고, 옛 시크릿 `DATABASE_URL`은 모든 버전을 비활성화했다. 아래는 당시 절차 기록이다. 아래 "되돌리기"는 옛 인스턴스가 없어 더는 쓸 수 없다.

GCP 권한이 필요한 작업이라 사람이 실행한다. 명령은 zsh 기준이고, 비밀번호는 화면·셸 기록에 남기지 않게 바로 Secret Manager로 넘긴다.

## 옛 구성과 바꾼 점

| 항목 | 옛(`bookok-dev-db`, 2026-12-21 삭제) | 지금(`bookok-prod-db`) |
|---|---|---|
| 버전 | PostgreSQL 16 | **PostgreSQL 17**(키즈 Supabase와 같음) |
| 사양 | `db-f1-micro`(공유 코어, 0.6GB) | `db-f1-micro` 그대로(결정 1) |
| 가용성 | 단일 존 | 단일 존 |
| 백업 | 자동 백업 7개 | 자동 백업 14개, 03:00 KST |
| 시점 복구(PITR) | 꺼짐 | **켬**, 로그 7일 |
| 접속 암호화 | 암호화 안 된 접속도 허용 | 암호화 접속만(`ENCRYPTED_ONLY`). Cloud Run 소켓과 Cloud SQL Studio는 그대로 된다 |
| 삭제 방지 | 켬 | 켬 |
| 유지보수 | 기본 | 일요일 04:00 KST(90일 삭제 04:00과 겹치지 않게 백업 03:00) |
| 테이블 주인·접속 사용자 | `bookok_app` | `bookok_app`(같은 이름. 옮긴 덤프의 소유자·권한이 그대로 맞는다) |
| 연결 | 서비스·작업 2개가 시크릿 `DATABASE_URL` | 새 시크릿 `DATABASE_URL_PROD`로 바꾼다. 되돌릴 때는 옛 시크릿으로 |

## 결정

| # | 항목 | 추천 | 이유 |
|---|---|---|---|
| 1 | 사양·가용성 | MVP 동안 `db-f1-micro`(공유 코어 0.6GB, 최대 연결 25), 단일 존. 연결 수가 20개 근처로 자주 오르거나, CPU가 계속 높거나, Cloud Run 인스턴스를 2대 이상으로 늘릴 때(#54) `db-g1-small`이나 전용 코어로 올린다(몇 분 재시작). 다중 존(HA)은 키즈·성인 앱이 모두 붙은 뒤 다시 본다 | 데이터가 수십 MB이고 요청도 적으며, 웹 MVP가 이미 이 사양으로 운영 중이다. 서버 연결 풀은 인스턴스 1대에 평소 5개·최대 15개(SQLAlchemy 기본값)라 작업·Studio 접속을 더해도 25개 안에 든다. 공유 코어는 SLA(가동률 미달 시 요금 크레딧)가 없지만 지금 북콕에는 필요 없다. 데이터 보호는 백업·PITR·삭제 방지가 맡는다. Cloud SQL에는 무료 등급이 없어 모든 인스턴스가 과금된다. 비용은 [가격 계산기](https://cloud.google.com/products/calculator)로 확인하고, 예산 알림은 결제 권한이 있는 소유자에게 요청한다 |
| 2 | 전환 중 쓰기 | 이용이 적은 시간에 내보내기 → 가져오기 → 서비스 전환을 몇 분 안에 하고, 그 사이 옛 DB에 들어온 쓰기는 버린다 | 그 사이 쓰기는 익명 추천 기록과 로그인 때 다시 만들어지는 회원 행뿐이다. 무손실이 필요하면 Database Migration Service(연속 복제)를 쓰지만 이 크기에는 과하다 |
| 3 | 역할 전환 때 만들 앱 로그인 이름 | `bookok_api`(09 문서 8장의 `bookok_app`을 바꾼다) | `bookok_app`은 이미 테이블 주인 이름이다 |

## 0. 준비 (운영 영향 없음)

1. 개인 조회 계정(`leesophy`)으로 지금 DB의 테이블별 행 수를 적어 둔다. 전환 뒤 비교에 쓴다.
   ```sql
   SELECT schemaname, relname, n_live_tup FROM pg_stat_user_tables ORDER BY 1, 2;
   SELECT version_num FROM alembic_version;  -- 0008이어야 한다(0009·0010은 새 인스턴스에만 적용)
   ```
2. `DATABASE_URL`의 모양만 확인한다(비밀번호는 가린다). 새 시크릿을 같은 모양으로 만든다.
   ```zsh
   gcloud secrets versions access latest --secret=DATABASE_URL --project=bookok-491905 \
     | sed -E 's#(//[^:]+:)[^@]*@#\1***@#'
   ```
   `postgresql://bookok_app:***@/bookok?host=/cloudsql/bookok-491905:asia-northeast3:bookok-dev-db` 모양이 아니면 아래 2단계의 주소를 그 모양에 맞춘다.

## 1. 새 인스턴스 만들기 (운영 영향 없음)

```zsh
P=bookok-491905
gcloud sql instances create bookok-prod-db --project=$P --region=asia-northeast3 \
  --database-version=POSTGRES_17 --edition=ENTERPRISE --tier=db-f1-micro \
  --availability-type=ZONAL --storage-type=SSD --storage-size=10 --storage-auto-increase \
  --backup-start-time=18:00 --retained-backups-count=14 \
  --enable-point-in-time-recovery --retained-transaction-log-days=7 \
  --ssl-mode=ENCRYPTED_ONLY --deletion-protection \
  --maintenance-window-day=SAT --maintenance-window-hour=19
```

- `--edition=ENTERPRISE`를 빼면 Enterprise Plus로 만들어져 공유 코어를 고를 수 없고 비싸다. 콘솔의 "샌드박스·개발·프로덕션" 카드도 기본 설정 묶음일 뿐 모두 유료이고 이 사양보다 크다
- 콘솔 기본 버전은 18이지만 17로 만든다(키즈 Supabase와 같고, CI의 16과 차이가 작다)
- 시간은 UTC다. 백업 18:00 = 03:00 KST, 유지보수 토 19:00 = 일 04:00 KST

## 2. 사용자·DB·시크릿 (운영 영향 없음)

```zsh
P=bookok-491905
CONN=${P}:asia-northeast3:bookok-prod-db   # zsh에서 $P:a…는 :a 수식어(절대경로)로 읽혀 주소가 깨진다
# postgres(관리자)와 bookok_app 비밀번호를 만들어 바로 Secret Manager에 넣는다. 화면에 나오지 않는다
PW=$(openssl rand -hex 24)
gcloud sql users set-password postgres -i bookok-prod-db --project=$P --password="$PW"
printf '%s' "$PW" | gcloud secrets create DB_ROOT_PASSWORD_PROD --project=$P --data-file=-
PW=$(openssl rand -hex 24)
gcloud sql users create bookok_app -i bookok-prod-db --project=$P --password="$PW"
printf 'postgresql://bookok_app:%s@/bookok?host=/cloudsql/%s' "$PW" "$CONN" \
  | gcloud secrets create DATABASE_URL_PROD --project=$P --data-file=-
unset PW
# 서비스·작업의 서비스 계정이 새 시크릿을 읽을 수 있게 한다(지금 DATABASE_URL과 같은 계정)
gcloud secrets add-iam-policy-binding DATABASE_URL_PROD --project=$P \
  --member=serviceAccount:api-gateway@$P.iam.gserviceaccount.com \
  --role=roles/secretmanager.secretAccessor
```

작업(`bookok-api-migrate`, `bookok-api-purge`)이 다른 서비스 계정을 쓰면 그 계정도 추가한다(`gcloud run jobs describe <작업> --format='value(spec.template.spec.template.spec.serviceAccountName)'`).

Cloud SQL Studio에서 `bookok_app`으로 `postgres` DB에 접속해 DB와 역할을 만든다. `bookok_app`이 DB 주인이어야 `public` 스키마에 테이블을 만들 수 있다. 역할은 가져올 덤프의 권한(`GRANT ... TO api_core`)이 걸릴 대상이다.

Studio는 여러 문장을 한 트랜잭션으로 실행하는데 `CREATE DATABASE`·`DROP DATABASE`는 트랜잭션 안에서 실행되지 않는다(`25001`). 그 문장은 편집기에 한 줄만 두고 따로 실행한다.

```sql
CREATE DATABASE bookok;   -- 이 줄만 먼저 따로 실행
```

```sql
CREATE ROLE api_core NOLOGIN;
CREATE ROLE api_kids NOLOGIN;
CREATE ROLE api_purge NOLOGIN;
```

개인 조회 계정 `leesophy`도 **가져오기 전에** 만든다. 덤프에 이 계정에 대한 권한(`GRANT ... TO leesophy`)이 있어 계정이 없으면 가져오기가 실패하고, 있으면 지금과 같은 권한이 그대로 붙는다. 비밀번호는 옛 인스턴스 것과 섞이지 않게 새 시크릿에 둔다.

```zsh
P=bookok-491905
PW=$(openssl rand -hex 24)
gcloud sql users create leesophy -i bookok-prod-db --project=$P --password="$PW"
printf '%s' "$PW" | gcloud secrets create DB_USER_LEESOPHY_PASSWORD_PROD --project=$P --data-file=-
unset PW
```

덤프의 권한 대상에는 `cloudsqlsuperuser`도 나오는데 Cloud SQL 인스턴스마다 기본으로 있는 역할이라 따로 만들지 않는다.

## 3. 리허설 (운영 영향 없음)

실제 전환과 같은 4·5단계를 한 번 해 보고 걸린 시간과 건수를 적는다. 끝나면 새 인스턴스의 `bookok` DB를 지우고(DB 주인인 `bookok_app`으로 `postgres` DB에 접속해 `DROP DATABASE bookok;`와 `CREATE DATABASE bookok;`를 한 줄씩 따로 실행. Cloud SQL의 `postgres`는 슈퍼유저가 아니라 `must be owner`로 막힌다) 실제 전환 때 다시 가져온다. 리허설은 4단계(가져오기와 행 수 비교)까지만 하고 서비스·작업 설정은 바꾸지 않는다. 0009·0010 적용은 실제 전환 때 한다. 가져오기 전에 덤프의 권한 대상 역할을 확인한다: `gcloud storage cat $F | grep -E '^(GRANT|REVOKE|ALTER .* OWNER TO|ALTER DEFAULT PRIVILEGES)' | grep -oE '(TO|FROM) [A-Za-z_"]+' | sort | uniq -c`. `bookok_app`·`api_*` 밖의 역할이 나오면 새 인스턴스에 먼저 만든다.

리허설 덤프에는 회원 데이터가 들어 있으니 행 수 비교가 끝나면 바로 지운다(`gcloud storage rm $F`). 실제 전환 때는 새로 내보낸다.

## 4. 전환: 내보내기·가져오기

이용이 적은 시간에 한다. 이 단계부터 5단계 끝까지 옛 DB에 들어온 쓰기는 새 DB에 없다(결정 2).

```zsh
P=bookok-491905
BUCKET=gs://bookok-db-transfer-$P   # 서울 리전, 공개 접근 차단. 없으면 만든다
gcloud storage buckets create $BUCKET --project=$P --location=asia-northeast3 \
  --uniform-bucket-level-access --public-access-prevention
# 두 인스턴스의 서비스 계정에 버킷 쓰기·읽기 권한
for I in bookok-dev-db bookok-prod-db; do
  SA=$(gcloud sql instances describe $I --project=$P --format='value(serviceAccountEmailAddress)')
  gcloud storage buckets add-iam-policy-binding $BUCKET \
    --member=serviceAccount:$SA --role=roles/storage.objectAdmin
done
F=$BUCKET/bookok-$(date +%Y%m%d-%H%M).sql
gcloud sql export sql bookok-dev-db $F --project=$P --database=bookok
gcloud sql import sql bookok-prod-db $F --project=$P --database=bookok --user=bookok_app --quiet
```

- 비밀번호 없이 Cloud SQL이 직접 내보내고 가져온다. 운영 `DATABASE_URL` 비밀번호를 꺼내지 않는다
- 덤프에는 회원 행과 추천 고민 원문이 들어 있다. 6단계에서 지운다
- 가져오기 오류가 `role ... already exists`나 `schema "public" already exists` 같은 이미 있는 객체뿐이면 무시해도 된다. 그 밖의 오류면 멈추고 전환하지 않는다

새 인스턴스에서 `leesophy`가 `permission denied`로 막히면 `postgres`로 `GRANT pg_read_all_data TO leesophy;`를 실행한다. 옛 인스턴스의 역할 소속은 DB 내보내기에 들어가지 않기 때문이다. 역할 소속은 인스턴스 단위라 리허설 때 한 번 주면 DB를 다시 만들어도 남는다.

그다음 개인 조회 계정으로 행 수를 새 인스턴스와 옛 인스턴스에서 세어 같은지 본다. 가져온 직후에는 `pg_stat_user_tables`의 `n_live_tup`이 비어 있을 수 있어 실제로 센다. `alembic_version`은 `0008`이다.

```sql
SELECT table_schema, table_name,
  (xpath('/row/c/text()', query_to_xml(
     format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text::int AS rows
FROM information_schema.tables
WHERE table_schema NOT IN ('pg_catalog','information_schema') AND table_type = 'BASE TABLE'
ORDER BY 1, 2;
```

## 5. 전환: 서비스와 작업을 새 인스턴스로

```zsh
P=bookok-491905; R=asia-northeast3
NEW=${P}:${R}:bookok-prod-db
# IMG: 0010까지 든 main 이미지(07-operations.md "배포"로 미리 빌드). 비어 있으면 실행하지 않는다
gcloud run services update bookok-api --project=$P --region=$R --image=$IMG \
  --set-cloudsql-instances=$NEW --update-secrets=DATABASE_URL=DATABASE_URL_PROD:latest
for J in bookok-api-purge bookok-api-migrate; do
  gcloud run jobs update $J --project=$P --region=$R --image=$IMG \
    --set-cloudsql-instances=$NEW --update-secrets=DATABASE_URL=DATABASE_URL_PROD:latest
done
gcloud run jobs execute bookok-api-migrate --project=$P --region=$R --wait   # 0008 → 0010
```

1. 서비스를 바꾼 직후 `/health`, 추천 한 번(웹), 로그의 DB 오류를 본다
2. 마이그레이션 작업이 끝나면 `alembic_version`이 `0010`, `kids` 스키마 테이블이 13개인지 본다(0009·0010은 빈 테이블만 더한다)
3. 탈퇴 삭제 작업(`bookok-api-delete-accounts`)을 그 사이 만들었으면 같은 두 값을 바꾼다

**되돌리기**(옛 인스턴스를 지운 2026-12-21부터는 쓸 수 없다. 새 DB 장애는 PITR·자동 백업으로 복구한다): 서비스 템플릿 자체를 옛 DB로 되돌린다. `update-traffic`으로 이전 리비전에 트래픽만 돌리면 템플릿은 새 DB를 가리킨 채 남아 다음 배포가 다시 새 DB로 간다.

```zsh
P=bookok-491905; R=asia-northeast3
OLD=${P}:${R}:bookok-dev-db
gcloud run services update bookok-api --project=$P --region=$R \
  --set-cloudsql-instances=$OLD --update-secrets=DATABASE_URL=DATABASE_URL:latest
gcloud run services update-traffic bookok-api --project=$P --region=$R --to-latest
for J in bookok-api-purge bookok-api-migrate; do
  gcloud run jobs update $J --project=$P --region=$R \
    --set-cloudsql-instances=$OLD --update-secrets=DATABASE_URL=DATABASE_URL:latest
done
```

급하면 먼저 `gcloud run services update-traffic bookok-api --project=$P --region=$R --to-revisions=<이전 리비전>=100`으로 트래픽을 돌리고, 바로 위 명령으로 템플릿을 되돌린다. 되돌리면 전환 뒤 새 DB에 들어온 쓰기는 옛 DB에 없다.

## 6. 정리와 확인

- 버킷의 덤프를 모두 지우고(리허설 덤프 포함) 비었는지 본다: `gcloud storage rm 'gs://bookok-db-transfer-bookok-491905/bookok-*.sql'` 뒤 `gcloud storage ls gs://bookok-db-transfer-bookok-491905/`가 아무것도 출력하지 않아야 한다. 다음 이관(#52)에 쓰지 않으면 버킷도 지운다
- **PITR 복원 시험**(#51 완료 조건): 몇 분 전 시점으로 복제본을 만들어 행 수를 보고 지운다
  ```zsh
  gcloud sql instances clone bookok-prod-db bookok-prod-db-pitr-test --project=bookok-491905 \
    --point-in-time=$(date -u -v-10M +%Y-%m-%dT%H:%M:%SZ)
  # 행 수 확인 뒤
  gcloud sql instances delete bookok-prod-db-pitr-test --project=bookok-491905
  ```
- **알림**(Monitoring > Alerting, 기존 채널 `bookok-api 알림`): CPU 80% 10분 이상, 디스크 사용 80% 이상, 연결 수 20개 이상(이 사양의 기본 최대 연결은 25). 이 알림이 자주 오면 사양을 올린다. 업타임 체크는 그대로다
- (2026-12-21 완료, #87) 일주일 문제없으면 옛 인스턴스를 지운다. 지우기 전에 최종 내보내기를 하나 남기고, 삭제 방지를 끈 뒤 지운다(`gcloud sql instances patch bookok-dev-db --no-deletion-protection`). 옛 시크릿 `DATABASE_URL`은 그 뒤 비활성화한다
- (2026-12-21 완료, #87) `07-operations.md`의 구성·자원 표와 이 문서의 "지금 구성"을 새 인스턴스 기준으로 고친다
