# bookok-api

연령·분야·분량과 고민을 받아 정보나루 인기 대출 도서 중 고민에 맞는 3권을 고르고, 추천 이유·소장 도서관·구매 링크와 함께 돌려주는 백엔드.

- 기획·설계: [docs/](docs/README.md)
- 개발 규칙과 명령: [CLAUDE.md](CLAUDE.md)

## 시작하기

```bash
uv sync
cp .env.example .env   # 키 입력
uv run pytest
uv run uvicorn app.main:app --reload
```

`/api/*`는 게이트웨이와 나눠 가진 공유 시크릿(`X-Gateway-Secret` 헤더)이 있어야 열린다. 로컬에서 직접 부르려면 `.env`의 `GATEWAY_SHARED_SECRET`에 `openssl rand -hex 32` 같은 임의 값을 넣고 같은 값을 헤더로 보낸다. 값이 비어 있으면 모든 요청이 401이다. 개발과 운영은 서로 다른 값을 쓰고, 값은 커밋하지 않는다.

피드백·클릭은 익명으로만 모으므로 IP를 로그에 남기지 않는다. uvicorn access log의 클라이언트 주소는 앱이 뜰 때 가려지고(`app/core/logging.py`), 운영에서 access log가 필요 없으면 `--no-access-log`로 띄워도 된다. 호출 제한기가 프로세스 단위라 운영은 워커 1개(`--workers 1`)로 띄운다.

## 현재 상태

구현됨: 추천(후보 조회, 책 정보·분량 필터, 임베딩 순위, 추천 이유), 소장 도서관 조회, 피드백·클릭 기록, 90일 삭제 작업(`jobs/purge.py`).

아직 없음: 조건 완화 제안(`relaxSuggestions`는 항상 빈 배열), 배포와 삭제 작업의 매일 실행 연결. 담당은 `docs/05-roles.md`.
