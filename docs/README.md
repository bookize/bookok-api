# 문서

독서 추천 개인화 서비스의 기획·설계 문서. 원본은 팀 공유 문서이며, 이 폴더는 개발 기준 시점의 사본이다.

| 문서 | 내용 |
|---|---|
| [01-intent.md](01-intent.md) | 의도 문서: 문제, 대상 사용자, 입력·출력, 품질 기준, 범위 |
| [02-design.md](02-design.md) | 설계 문서: 서비스·추천 흐름, 아키텍처, 데이터 모델, 기술 스택, 프로젝트 구조 |
| [03-api-spec.md](03-api-spec.md) | API 명세: 엔드포인트별 요청·응답 필드, 공통 규칙·오류 |
| [04-open-api.md](04-open-api.md) | 외부 Open API(정보나루·예스24) 사용 범위, 필드 매핑, 약관 검토 |
| [05-roles.md](05-roles.md) | 역할분담과 0일차 인터페이스 계약 |
| [06-appendix.md](06-appendix.md) | 확장안, 추천 방식 비교 |
| [07-operations.md](07-operations.md) | 운영(GCP): 배포, 도메인, 90일 삭제 스케줄, 로그, 모니터링 |
| [07-quality-metrics.md](07-quality-metrics.md) | 추천·검색 품질 지표, 인메모리 라이브 평가 + LLM Judge 체계, Neon DB 집계 SQL |
| [08-quality-experiments.md](08-quality-experiments.md) | 베이스라인 및 라운드별 품질 개선 실험 결과 누적 기록 |

인터페이스 계약의 기준은 코드(`app/features/*/schemas.py`, 단계 함수 시그니처)다. 문서와 다르면 코드가 맞다.
