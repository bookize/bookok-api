# 추천 순위·이유 평가 세트 (`tests/eval`)

- `cases.json`: 연령(초등·청소년·20~60대) × KDC(0~9) × 분량 구간(`0-200`, `201-350`, `351+`, `any`) 조합 30개 고민 케이스 (`expected_isbns` 포함)
- `fixtures/books.json`: `Book` 스키마 기준 샘플 도서 30권 (BE-2 예스24 fixtures 확보 시 교체 가능)
- `run_eval.py`: `rank` → `explain` 일괄 실행기 (프로덕션 `books.filter_pages` 사용) 및 단일 케이스 라이브 콘솔 점검(`--spot-check`)
- `score.py`: `Hit@3`, `LLM Reason Coverage`, `Underfill Rate`, 이유 품질 자동 채점 및 순위 적합도(0/1/2) 집계·리포트 생성기

자세한 지표 체계와 CI 경계는 [docs/07-quality-metrics.md](../../docs/07-quality-metrics.md)를 참고합니다.

## 실행 방법

### 1) 오프라인 파이프라인 점검 (`--dry-run`, PR CI 자동 포함)

```bash
uv run pytest tests/eval/test_score.py
uv run python tests/eval/run_eval.py --dry-run --output tests/eval/results/dry-run.json
uv run python tests/eval/score.py tests/eval/results/dry-run.json --report tests/eval/results/dry-run.md
```

### 2) 실제 OpenAI / OpenRouter API로 픽스처 벤치마크 실측

`.env`에 `AI_API_KEY`(필요 시 `AI_BASE_URL`)를 설정한 뒤 실행합니다.

```bash
uv run python tests/eval/run_eval.py --output tests/eval/results/latest.json
uv run python tests/eval/score.py tests/eval/results/latest.json --report tests/eval/results/latest.md
```

### 3) 단일 케이스 라이브 스팟체크 (콘솔 출력 전용, 파일 저장 없음)

```bash
uv run python tests/eval/run_eval.py --spot-check eval-30
```
