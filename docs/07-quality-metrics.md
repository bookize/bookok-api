# 추천·검색 품질 지표 및 재귀 개선 평가 체계

`bookok-api`의 실제 추천 품질을 **실데이터(정보나루 + 예스24)** 기반으로 객관적으로 측정하고, **수정 → 자동 측정 → 지표 비교 → 채택/폐기** 루프를 반복하기 위한 평가 체계다.

- 평가 지표 및 방법론: 본 문서 / 라운드별 실측·비교 기록: [08-quality-experiments.md](08-quality-experiments.md)

## 1. 평가 구조: 인메모리 라이브 평가 + LLM Judge

합성 픽스처([tests/eval/](../tests/eval/README.md))는 배선·회귀 확인에는 유용하지만 주제 분포와 소개문 스타일이 인위적이라 실서비스 순위 역전을 변별하지 못한다. 품질 개선 의사결정은 **세션 단위 인메모리 라이브 평가**([scripts/eval_live.py](../scripts/eval_live.py))를 기준으로 삼는다.

1. **실데이터 1회 로드 (RAM)**: 대표 시나리오 12건([scripts/live_scenarios.json](../scripts/live_scenarios.json))에 대해 정보나루 → 예스24 → 쪽수 필터 풀을 세션 메모리에 로드(중복 ISBN 메모리 캐시, 디스크 저장 없음).
2. **풀 전체 자동 정답 채점 (LLM Judge)**: 독립 상위 모델(`gpt-4o`, `temperature=0.0`)이 필터 통과 도서 전체에 고민 적합도 `0 / 1 / 2`점을 부여.
   - `2` (직접 적합): 책의 핵심 주제가 고민의 원인·상황·해결 방향과 직접 맞닿아 있음
   - `1` (부분 적합): 인접 관점·실천으로 유의미한 도움을 줄 수 있음
   - `0` (부적합): 주제적 접점이 약하거나 억지로 연결해야만 설명 가능함
3. **재귀적 A/B 비교**: 동일한 실데이터 풀과 동일한 Judge 정답 기준 위에서 `baseline`과 개선 전략을 비교하고, 프로세스 종료 시 예스24 데이터와 임베딩 벡터를 메모리에서 즉시 폐기한다.

> **약관·보안 준수 (`CLAUDE.md`)**: 예스24 원문(제목·소개·목차·표지)과 임베딩 벡터는 파일·DB에 저장하지 않으며, 출력에는 `시나리오 ID`, `ISBN-13`, 정보나루 서명, 점수·순위·집계 수치만 남긴다(`concern` 원문 비출력).

## 2. 핵심 품질 지표 (4축 — 병목 분리형)

| 축 | 지표 | 진단 대상 병목 | 정의 |
| --- | --- | --- | --- |
| **① 후보·필터** | **`Pool Hit Rate`** | 1~3단계 (`candidates`, `books`) | 쪽수 필터 후 풀에 Judge `2점` 도서가 ≥1권 포함된 시나리오 비율. 낮으면 후보 풀 확대·하이브리드 수집 필요 |
| **② 순위 품질** | **`NDCG@3`** *(보조: `Hit@1`, `Hit@3`)* | 4단계 (`rank`) | 풀 안의 `2점`/`1점` 도서를 Top-3(특히 1위)로 끌어올린 정도 (`gain = 2^rel - 1`). `Pool Hit Rate`가 높은데 낮으면 임베딩·재순위 개선 대상 |
| **③ 설명 품질** | **`Forced LLM Rate`** *(억지 연결률)* | 5단계 (`explain`) | Top-3 중 Judge `0점`(부적합) 도서에 `reasonType="llm"`이 부여된 비율. 보조로 `grade2_llm_coverage`(2점 도서의 LLM 이유 비율) 추적 |
| **④ 가드레일** | **`latency_ms` (p50/p95), `예상 AI 비용`** | 운영 트레이드오프 | 4~5단계 AI 지연시간 및 요청당 추정 비용(\$/req) |

## 3. 실행 방법

```bash
# 1) 전체 12개 시나리오 라이브 베이스라인 + Judge 검수 목록 출력
uv run python scripts/eval_live.py --show-judge

# 2) 특정 시나리오만 빠른 진단 (예: 집중력 역전 live-01, 쇼츠 중독 live-06)
uv run python scripts/eval_live.py --ids live-01,live-06 --show-judge

# 3) 동일 풀·동일 Judge 기준 전략 A/B 비교
uv run python scripts/eval_live.py --strategies baseline,<실험전략명>
```

## 4. 온라인 지표 집계 SQL (Neon Postgres)

트래픽 유입 후 `selection`, `embedding_model`, `llm_model`, `degraded` 세그먼트별 실사용 반응(`like`/`dislike`/`already_read`, `CTR`)과 운영 건전성(`latency_ms` p95)을 집계한다.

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
