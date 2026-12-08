# API 명세

백엔드(FastAPI)가 프런트엔드에 여는 API 요약이다. 기준은 백엔드 OpenAPI(`openapi.json`)이고, 코드 값은 정보나루 코드 체계(Open API 탭)를 따른다.

## 엔드포인트

| 메서드·경로 | 역할 |
| --- | --- |
| `POST /api/recommendations` | 추천 결과 |
| `GET /api/books/{isbn}/libraries?region=` | 소장 도서관·대출 가능 여부 |
| `POST /api/feedback` | 추천 피드백(책별 좋아요/이미 읽었어요/별로예요, 책당 1회) |
| `POST /api/clicks` | 링크 클릭 기록(예스24 구매 링크) |

## 추천

```json
// POST /api/recommendations 요청
{
  "ageGroup": "30",
  "kdc": ["1", "8"],
  "pageRange": "201-350",
  "concern": "이직을 고민 중인데 용기가 나지 않아요"
}
```

```json
// 응답 200
{
  "requestId": "6f1c2e7a-…",
  "concernApplied": true,
  "items": [
    {
      "isbn": "9791100000000",
      "title": "…",
      "author": "…",
      "coverUrl": "…",
      "pages": 248,
      "reason": "…",
      "reasonType": "llm",
      "buyUrl": "…"
    }
  ],
  "relaxSuggestions": [
    { "field": "pageRange", "value": "any", "extraCount": 4 }
  ]
}
```

**요청 필드**

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `ageGroup` | string | 필수 | 정보나루 연령 코드: 8(초등) / 14(청소년) / 20 / 30 / 40 / 50 / 60(60세 이상) |
| `kdc` | string\[\] (1\~3개) | 필수 | KDC 대주제 코드 0\~9, 중복 없이 |
| `pageRange` | string | 필수 | `0-200` / `201-350` / `351+` / `any` |
| `concern` | string | 필수 | 고민. 빈 문자열 불가, 최대 500자 |

**응답 필드**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `requestId` | string(uuid) | 추천 요청 ID. 피드백·클릭에 씀 |
| `concernApplied` | boolean | `false`면 임베딩 장애로 대출순 3권(프런트는 고민 미반영을 알림) |
| `items` | Item\[\] (0\~3개) | 추천 책, 순위 순 |
| `items[].isbn` | string(13자리) | ISBN-13 |
| `items[].title` | string | 제목 |
| `items[].author` | string | 저자 |
| `items[].coverUrl` | string(URL) | 예스24 표지 |
| `items[].pages` | integer \| null | 쪽수. 예스24에 없으면 `null` |
| `items[].reason` | string | 추천 이유 |
| `items[].reasonType` | string | `llm` / `template`(LLM 장애·검사 실패 시 템플릿 문장) |
| `items[].buyUrl` | string(URL) | 예스24 상품 상세 링크. 출처 표기와 함께 표시 |
| `relaxSuggestions` | RelaxSuggestion\[\] | 결과가 3권 미만일 때만 채움, 아니면 빈 배열 |
| `relaxSuggestions[].field` | string | 넓힐 입력 필드 이름(예: `pageRange`) |
| `relaxSuggestions[].value` | string | 바꿀 값 |
| `relaxSuggestions[].extraCount` | integer | 그렇게 바꾸면 늘어나는 권수 |

## 소장 도서관

```json
// GET /api/books/9791100000000/libraries?region=11230 응답 200
{
  "status": "ok",
  "baseDate": "2026-11-23",
  "libraries": [
    {
      "name": "…도서관",
      "address": "…",
      "homepage": "…",
      "latitude": 37.5810398,
      "longitude": 126.982952,
      "loanAvailable": true
    }
  ]
}
```

**요청**

| 위치 | 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- | --- |
| 경로 | `isbn` | string(13자리) | 필수 | 추천 결과의 ISBN |
| 쿼리 | `region` | string | 필수 | 정보나루 세부지역 코드 5자리(dtl\_region, 코드표에 있는 값만). 동네를 입력했고 사용자가 책의 소장 도서관을 펼칠 때만 호출 |

**응답 필드**

| 필드 | 타입 | 설명 |
| --- | --- | --- |
| `status` | string | `ok` / `none`(소장처 없음) / `unavailable`(정보나루 장애) |
| `baseDate` | string(YYYY-MM-DD) | 대출 가능 여부 기준일(전날) |
| `libraries` | Library\[\] (0\~5개) | 소장 도서관 |
| `libraries[].name` | string | 도서관 이름 |
| `libraries[].address` | string | 주소 |
| `libraries[].homepage` | string(URL) \| null | 도서관 홈페이지. 소장 도서관 링크 클릭은 아직 기록하지 않는다 |
| `libraries[].latitude` | number \| null | 위도(정보나루 `latitude`, 값이 없으면 `null`) |
| `libraries[].longitude` | number \| null | 경도(정보나루 `longitude`, 값이 없으면 `null`) |
| `libraries[].loanAvailable` | boolean \| null | `baseDate` 기준 대출 가능 여부(확인 실패 시 `null`) |

## 추천 피드백

```json
// POST /api/feedback 요청
{
  "requestId": "6f1c2e7a-…",
  "isbn": "9791100000000",
  "vote": "like"
}
```

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `requestId` | string(uuid) | 필수 | 추천 응답의 `requestId` |
| `isbn` | string(13자리) | 필수 | 그 추천에 있던 책 |
| `vote` | string | 필수 | `like`(좋아요) / `already_read`(이미 읽었어요) / `dislike`(별로예요) |

- 성공하면 204(본문 없음). 책당 1회, 수정·취소 없음(같은 책에 다시 보내면 409). 없는 `requestId`이거나 그 추천에 없던 `isbn`이면 404. 추천 조건은 서버가 저장된 요청에서 찾으므로 보내지 않는다
- `already_read`는 추천 품질이 아니라 중복 추천을 보여 주는 값이라, 긍정률에는 넣지 않고 따로 집계한다([기획 > 품질 기준](01-intent.md))

## 링크 클릭

```json
// POST /api/clicks 요청
{
  "requestId": "6f1c2e7a-…",
  "isbn": "9791100000000",
  "target": "buy"
}
```

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `requestId` | string(uuid) | 필수 | 추천 응답의 `requestId` |
| `isbn` | string(13자리) | 필수 | 누른 링크의 책 |
| `target` | string | 필수 | `buy`(예스24 구매 링크). 소장 도서관 링크는 이번 범위가 아니라 `library`는 400 |

- 성공하면 204(본문 없음). 같은 책을 여러 번 눌러도 매번 기록한다. 없는 `requestId`이거나 그 추천에 없던 `isbn`이면 404
- 프런트는 `navigator.sendBeacon`으로 보내고 응답을 기다리지 않는다. 실패해도 이동은 막지 않는다
- `sendBeacon(url, JSON.stringify(body))`는 `Content-Type: text/plain`으로 가므로, 이 엔드포인트는 `text/plain` 본문도 JSON으로 읽는다(`application/json`도 그대로 받는다). 피드백은 `application/json`만 받는다

## 공통 규칙·오류

| HTTP | 경우 | 본문 |
| --- | --- | --- |
| 400 | 입력 검증 실패 | `{"error": "invalid_input", "field": "kdc"}` |
| 401 | 게이트웨이 공유 시크릿이 없거나 틀림 | `{"error": "unauthorized"}` |
| 429 | 요청 제한 초과(게이트웨이가 보낸 요청에는 적용하지 않음) | `{"error": "rate_limited"}` |
| 503 | 외부 API 장애로 결과를 만들 수 없음 | `{"error": "upstream_unavailable"}` |
| 404 | 피드백·클릭 대상 추천·도서가 없음 | `{"error": "not_found"}` |
| 409 | 같은 책에 피드백을 이미 보냄 | `{"error": "already_submitted"}` |

- **인증**: `/api/*`는 서버 간 호출 전용이다. 게이트웨이(`bookok-app`)가 `X-Gateway-Secret` 헤더에 공유 시크릿(`GATEWAY_SHARED_SECRET`)을 실어 보내야 하고, 없거나 틀리면 401이다. 서버에 시크릿이 설정되지 않았으면 모든 요청이 401이다. 검사가 입력 검증과 요청 제한보다 먼저 돌아서, 401 요청은 제한 횟수를 쓰지 않는다. 시크릿은 브라우저(프런트)에 두지 않는다. `openapi.json`·`/docs`는 대상이 아니다
- **필드 표기**: JSON 필드는 camelCase다. 백엔드 스키마는 공통 베이스 모델(`alias_generator=to_camel`, `populate_by_name=True`)을 상속하고, 응답은 항상 `response_model`로 돌려준다(dict를 직접 반환하면 snake\_case가 섞임). 값(`invalid_input`, `loan_order` 등)과 쿼리 파라미터(`region`)는 그대로 쓴다
- 입력 검증은 서버에서도 한다. 피드백·클릭에는 IP 기준 요청 제한(IP 하나당 1분에 합쳐서 60회, IP·사용자 식별자는 저장하지 않음)이 있지만, 게이트웨이 공유 시크릿이 검증된 요청에는 적용하지 않는다. 게이트웨이 뒤에서는 모든 사용자가 게이트웨이 IP 하나로 보이기 때문이다. 사용자 기준 요청 제한은 게이트웨이가 맡는다
- 일부 장애는 오류 대신 200으로 돌려주고 필드로 알린다(`concernApplied`, `status: unavailable`)
