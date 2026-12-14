# 문서

북콕 공용 백엔드(`bookok-api`)의 기획·설계 문서. 01~06은 1단계 독서 추천 서비스의 기획·설계로, 원본은 팀 공유 문서이고 이 폴더는 개발 기준 시점의 사본이다. 07 이후는 공용 백엔드 전환(#45) 문서다.

| 문서 | 내용 |
|---|---|
| [01-intent.md](01-intent.md) | 의도 문서: 문제, 대상 사용자, 입력·출력, 품질 기준, 범위 |
| [02-design.md](02-design.md) | 설계 문서: 서비스·추천 흐름, 아키텍처, 데이터 모델, 기술 스택, 프로젝트 구조 |
| [03-api-spec.md](03-api-spec.md) | API 명세: 단계별(1·2·3) 엔드포인트, 엔드포인트별 요청·응답 필드, 공통 규칙·오류 |
| [04-open-api.md](04-open-api.md) | 외부 Open API(정보나루·예스24) 사용 범위, 필드 매핑, 약관 검토 |
| [05-roles.md](05-roles.md) | 추천 기능의 역할분담과 0일차 인터페이스 계약(추천 기능에만 적용) |
| [06-appendix.md](06-appendix.md) | 확장안, 추천 방식 비교 |
| [07-operations.md](07-operations.md) | 운영(GCP): 배포, 도메인, 90일 삭제 스케줄, 로그, 모니터링 |
| [08-shared-db.md](08-shared-db.md) | 공유 DB 설계(초안): 통합 ERD, 키즈 테이블 이관 규칙, 키즈 데이터 접근 분리, 팀 쟁점 |
| [09-shared-backend.md](09-shared-backend.md) | 공용 백엔드 기반: 인증(Firebase·전환기 Supabase), 회원, 경로와 권한, 앱 구분(App Check), 탈퇴, 호출 제한 |
| [10-prod-db.md](10-prod-db.md) | 운영 DB 인스턴스 옮기기(#51): 새 인스턴스 사양, 시점 복구, 전환·되돌리기 절차 |
| [07-quality-metrics.md](07-quality-metrics.md) | 추천·검색 품질 지표, 인메모리 라이브 평가 + LLM Judge 체계, Neon DB 집계 SQL |
| [08-quality-experiments.md](08-quality-experiments.md) | 베이스라인 및 라운드별 품질 개선 실험 결과 누적 기록 |

인터페이스 계약의 기준은 코드(`app/features/*/schemas.py`, 단계 함수 시그니처)다. 문서와 다르면 코드가 맞다. BE 3명 합의로만 바꾸는 계약은 추천 기능(`05-roles.md`)에만 적용한다.
