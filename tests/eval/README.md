# 추천 순위·이유 평가 세트 (`tests/eval`)

- `cases.json`: 연령(초등·청소년·20~60대) × KDC(0~9) × 분량 구간(`0-200`, `201-350`, `351+`, `any`) 조합 29개 고민 케이스
- `fixtures/books.json`: `Book` 스키마 기준 샘플 도서 30권 (BE-2 예스24 fixtures 확보 시 교체 가능)
- `run_eval.py`: `rank` → `explain` 일괄 실행기 (`fixtures/books.json`은 `Book` 스키마 기준이라 `page_range`만 필터링하며, 실서비스의 KDC 사전 필터링은 BE-1 `fetch_candidates`가 담당)
- `score.py`: 이유 품질 자동 채점(근거 외 내용 0건) 및 순위 적합도(0/1/2) 집계·리포트 생성기

## 실행 방법

### 1) 오프라인 파이프라인 점검 (`--dry-run`)

```bash
uv run python tests/eval/run_eval.py --dry-run --output tests/eval/results/dry-run.json
uv run python tests/eval/score.py tests/eval/results/dry-run.json --report tests/eval/results/dry-run.md
```

### 2) 실제 OpenAI / OpenRouter API로 1회 실측

`.env`에 `AI_API_KEY`(필요 시 `AI_BASE_URL`)를 설정한 뒤 실행합니다.

```bash
uv run python tests/eval/run_eval.py --output tests/eval/results/latest.json
uv run python tests/eval/score.py tests/eval/results/latest.json --interactive --report tests/eval/results/latest.md
```
