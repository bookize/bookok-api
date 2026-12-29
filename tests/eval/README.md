# 추천 순위·이유 평가 세트 (`tests/eval`)

- `cases.json`: 연령(초등·청소년·20~60대) × KDC(0~9) × 분량 구간(`0-200`, `201-350`, `351+`, `any`) 조합 30개 고민 케이스 (`expected_isbns` 포함)
- `fixtures/books.json`: `Book` 스키마 기준 샘플 도서 30권 (BE-2 예스24 fixtures 확보 시 교체 가능)
- `run_eval.py`: `rank` → `explain` 일괄 실행기 (프로덕션 `books.filter_pages` 사용) 및 단일 케이스 라이브 콘솔 점검(`--spot-check`)
- `score.py`: `Hit@3`, `LLM Reason Coverage`, `Underfill Rate`, 이유 품질 자동 채점 및 순위 적합도(0/1/2) 집계·리포트 생성기

PR CI는 외부 호출이 없는 `--dry-run`까지만 돌립니다. 실제 모델을 쓰는 측정은 비용이 들어 사람이 실행합니다. 지금까지의 결론은 [docs/design.md](../../docs/design.md)의 '품질 실험'에 있습니다.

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

### 4) 실제 예스24 검색 결과로 전략 비교 (`scripts/eval_live.py`)

`YES24_KEY`와 `AI_API_KEY`가 필요하고 두 API를 실제로 부릅니다. 시나리오는 `scripts/live_scenarios.json`에 있습니다. 예스24 원문과 고민 원문은 파일이나 로그에 남기지 않습니다.

```bash
uv run python scripts/eval_live.py --strategies baseline,prod
```

## 실사용 지표 (웹 DB)

추천 방식과 장애 여부별로 지연과 피드백·클릭을 봅니다. 읽기 전용 계정으로 실행합니다.

- 긍정률: `like / (like + dislike)`. 아래 SQL의 `like_rate`는 `already_read`까지 분모에 넣으므로 값이 다릅니다
- 중복 추천률(`already_read_rate`): 이미 읽은 책의 비율. 추천이 틀린 것과 구분해 봅니다
- 클릭률(`request_ctr`): 구매 링크를 누른 요청의 비율

목표 값은 정하지 않았습니다.

```sql
WITH req AS (
    SELECT
        request_id,
        selection,
        COALESCE(embedding_model, 'none') AS embedding_model,
        COALESCE(llm_model, 'none') AS llm_model,
        CASE WHEN cardinality(degraded) = 0 THEN 'none'
             ELSE array_to_string(degraded, ',') END AS degraded_flags,
        latency_ms
    FROM recommendation_request
    WHERE created_at >= NOW() - INTERVAL '30 days'
      AND result_count > 0
),
item_agg AS (
    SELECT
        r.selection,
        r.embedding_model,
        r.llm_model,
        r.degraded_flags,
        r.request_id,
        r.latency_ms,
        i.isbn,
        i.reason_type,
        f.vote,
        EXISTS (
            SELECT 1 FROM recommendation_click c
            WHERE c.request_id = i.request_id AND c.isbn = i.isbn AND c.target = 'buy'
        ) AS item_clicked
    FROM req r
    JOIN recommendation_item i ON i.request_id = r.request_id
    LEFT JOIN recommendation_feedback f
      ON f.request_id = i.request_id AND f.isbn = i.isbn
)
SELECT
    selection,
    embedding_model,
    llm_model,
    degraded_flags,
    COUNT(DISTINCT request_id) AS requests,
    ROUND(PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY latency_ms)::numeric, 0) AS latency_p50_ms,
    ROUND(PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY latency_ms)::numeric, 0) AS latency_p95_ms,
    ROUND(COUNT(*) FILTER (WHERE reason_type = 'llm')::numeric / NULLIF(COUNT(*), 0), 4) AS llm_reason_coverage,
    ROUND(COUNT(DISTINCT request_id) FILTER (WHERE item_clicked)::numeric / NULLIF(COUNT(DISTINCT request_id), 0), 4) AS request_ctr,
    ROUND(COUNT(DISTINCT (request_id, isbn)) FILTER (WHERE item_clicked)::numeric / NULLIF(COUNT(*), 0), 4) AS item_ctr,
    ROUND(COUNT(*) FILTER (WHERE vote = 'like')::numeric / NULLIF(COUNT(vote), 0), 4) AS like_rate,
    ROUND(COUNT(*) FILTER (WHERE vote = 'dislike')::numeric / NULLIF(COUNT(vote), 0), 4) AS dislike_rate,
    ROUND(COUNT(*) FILTER (WHERE vote = 'already_read')::numeric / NULLIF(COUNT(vote), 0), 4) AS already_read_rate
FROM item_agg
GROUP BY selection, embedding_model, llm_model, degraded_flags
ORDER BY requests DESC;
```
