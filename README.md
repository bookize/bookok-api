# bookok-api

북콕 공용 백엔드. 웹, 키즈 앱, 성인 앱이 이 서비스 하나만 호출한다(#45).

- 1단계(웹 MVP): 연령·분야·분량과 고민을 받아 정보나루 인기 대출 도서 중 고민에 맞는 3권을 고르고, 추천 이유·소장 도서관·구매 링크와 함께 돌려준다
- 2단계(키즈 데이터 이관): 로그인(Firebase), 통합 회원, 키즈 전용 API(`/api/kids/*`). 설계는 [docs/09-shared-backend.md](docs/09-shared-backend.md)
- 3단계(일반 앱): 성인 앱의 독서 기록·통계(#56)

- 기획·설계: [docs/](docs/README.md)
- 개발 규칙과 명령: [CLAUDE.md](CLAUDE.md)

## 시작하기

```bash
uv sync
cp .env.example .env   # 키 입력
uv run pytest
uv run uvicorn app.main:app --reload
```

피드백·클릭은 익명으로만 모으므로 IP를 로그에 남기지 않는다. uvicorn access log의 클라이언트 주소는 앱이 뜰 때 가려지고(`app/core/logging.py`), 운영에서 access log가 필요 없으면 `--no-access-log`로 띄워도 된다. 호출 제한기가 프로세스 단위라 운영은 워커 1개(`--workers 1`), 인스턴스 1개로 띄운다(#54). 운영에서는 `TRUSTED_PROXY_HOPS`(Cloud Run 직접 1, 로드밸런서 경유 2)와 `CORS_ORIGINS`를 설정한다. uvicorn `--forwarded-allow-ips='*'`는 위조 가능한 IP를 믿게 되므로 쓰지 않는다.

## 현재 상태

구현됨: 고민만으로 추천(검색어 LLM, 예스24 검색 후보, LLM 재순위, 추천 이유), 결과 확인 전 프로필, 소장 도서관 조회, 피드백·클릭 기록, 90일 삭제 작업(`jobs/purge.py`), 이메일 일괄 삭제(`jobs/purge_emails.py`). 추천 담당은 `docs/05-roles.md`.

진행 중: 로그인·회원·키즈 API 경계(#48). 단계별 엔드포인트는 [docs/03-api-spec.md](docs/03-api-spec.md).
