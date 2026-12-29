# bookok-api

북콕 공용 백엔드. 웹, 키즈 앱, 성인 앱이 이 서비스 하나만 호출한다.

- 웹: 고민을 받아 예스24 도서 중 맞는 3권을 고르고, 이유·소장 도서관·구매 링크와 함께 돌려준다
- 성인 앱: 독서 기록, 통계, 목표, AI 사서
- 키즈 앱: 자녀별 독서 기록·목표, 문해력 진단, 추천, 커뮤니티

## 문서

- [docs/intent.md](docs/intent.md): 무엇을 왜 만드는지
- [docs/design.md](docs/design.md): 결정과 이유
- [docs/operations.md](docs/operations.md): 구성, 배포, 되돌리기
- [openapi.json](openapi.json): API 명세(실행 중에는 `/docs`)
- [CLAUDE.md](CLAUDE.md): 개발 규칙과 명령

진행 상황은 [이슈](https://github.com/bookize/bookok-api/issues)에서 관리한다.

## 시작하기

```bash
uv sync
cp .env.example .env   # 키 입력. WEB_DATABASE_URL이 없으면 앱이 시작하지 않는다
uv run pytest
uv run uvicorn app.main:app --reload
```

호출 제한을 프로세스 메모리에서 세므로 워커와 인스턴스는 1개로 띄운다. uvicorn `--forwarded-allow-ips='*'`는 위조할 수 있는 IP를 믿게 되므로 쓰지 않는다.
