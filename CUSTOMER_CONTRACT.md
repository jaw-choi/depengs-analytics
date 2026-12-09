# Depengs GamePulse — Customer Agent 결과 전달 규격

Customer Agent의 분석 결과를 Trend Marketing Agent가 마케팅 전략과 홍보 초안에 활용합니다.
레포는 각자 따로 관리하고, 결과는 공통 S3 버킷의 JSON 파일로만 주고받습니다.

## 1. 함께 받을 파일

아래 두 파일을 Customer Agent 레포에 복사해서 사용합니다.

| 파일 | 용도 |
|---|---|
| `customer_insight.example.json` | 이 형식대로 결과를 만들어 주세요. Mock 예시라서 `"demo": true`입니다. |
| `customer_insight.schema.json` | 업로드 전 자동 검증용 JSON Schema |

## 2. 업로드 위치

```text
s3://depengs-gamepulse-analysis-021151941081/customer/latest.json                         가장 최근에 성공한 결과
s3://depengs-gamepulse-analysis-021151941081/customer/history/YYYY-MM-DD/<run_id>.json    실행할 때마다 저장
```

- 공통 접두사를 쓰기로 합의했다면 경로 앞에 붙입니다. 예: `gamepulse/customer/latest.json`
- 분석에 성공했을 때만 `latest.json`을 덮어써 주세요. 실패한 실행은 `history/`에만 저장합니다.
- 개발용 Mock 데이터는 `demo/customer/latest.json`에 올려 주세요. 실제 경로에는 올리지 않습니다.
- 인코딩은 UTF-8입니다.

## 3. 최상위 구조

```json
{
  "schema_version": "1.0",
  "agent_name": "customer_agent",
  "generated_at": "2026-12-09T10:00:00+00:00",
  "status": "success",
  "demo": false,
  "run_id": "20261209T100000Z-a1b2c3d4",
  "data_sources": [{"name": "athena_gameplay_events", "type": "athena", "record_count": 1200}],
  "summary": "분석 요약 2~3문장",
  "metrics": {},
  "insights": [],
  "limitations": ["표본이 12명으로 작음"]
}
```

| 필드 | 규칙 |
|---|---|
| `schema_version` | `"1.0"` 고정 |
| `agent_name` | `"customer_agent"` 고정 |
| `generated_at` | ISO 8601 형식, **타임존 필수** (`+00:00` 또는 `Z`) |
| `status` | `success` / `partial` / `failed` 중 하나 |
| `demo` | 실제 결과는 `false`, Mock은 `true` |
| `run_id` | 선택 항목. 영문, 숫자, `.`, `_`, `-`만 사용 |
| `data_sources` | 항목마다 `name`, `type`은 필수이고 `uri`, `record_count`, `collected_at`은 선택 |
| `metrics` | 자유 형식이며 원하는 수치를 넣으면 됩니다. |

## 4. 인사이트 항목 (`insights[]`)

```json
{
  "insight_id": "cust-human-strategy-01",
  "source_type": "human",
  "category": "Strategy",
  "sentiment": "positive",
  "finding": "사람 플레이테스터 12명 중 9명이 타워 배치 조합을 바꿔가며 다시 플레이하고 싶다고 응답",
  "evidence": [
    {"type": "metric", "value": 9, "description": "positive_strategy_responses"},
    {"type": "sample_size", "value": 12, "description": "human_playtest_participants"}
  ],
  "recommendation": "배치 조합의 재미를 핵심 메시지 후보로 사용",
  "marketing_eligible": true
}
```

| 필드 | 규칙 |
|---|---|
| `insight_id` | 파일 안에서 중복 불가. 마케팅 결과에서 이 ID로 인용합니다. |
| `source_type` | `human`(사람 플레이 테스트), `ai`(AI 자동 플레이), `gameplay_telemetry`(플레이 로그/Athena), `other` |
| `category` | 아래 공통 VOC 10개 중 하나 |
| `sentiment` | `positive` / `negative` / `neutral` |
| `finding` | 발견 내용. 비워 둘 수 없습니다. |
| `evidence` | 1개 이상. `type`은 `metric` / `sample_size` / `review_id` / `query` / `note` 중 하나이고, `value`는 실제 계산 값입니다. |
| `recommendation` | 권장 조치 (빈 문자열 가능) |
| `marketing_eligible` | 홍보 문구에서 **자사 게임의 사실**로 써도 되는 결과만 `true` |

명시하지 않은 필드는 추가할 수 없습니다. 추가 정보가 필요하면 `metrics`에 넣어 주세요.

**공통 VOC 카테고리**

| 코드 | 의미 | 코드 | 의미 |
|---|---|---|---|
| `Difficulty` | 난이도 | `UX_UI` | 조작 및 인터페이스 |
| `Balance` | 밸런스 | `Performance` | 버그, 렉, 크래시 |
| `Strategy` | 전략 및 빌드 다양성 | `Content` | 콘텐츠 다양성 |
| `Progression` | 성장 및 보상 | `Price` | 가격 |
| `Replayability` | 반복 플레이 재미 | `Other` | 기타 |

## 5. 꼭 지켜야 할 규칙

1. **사람과 AI 테스트 결과를 구분해 주세요.** 같은 인사이트에 섞지 않고 `source_type`을 각각 `human`, `ai`로 표시합니다.
2. **AI 결과(`ai`)는 `marketing_eligible: false`로 두세요.** AI 플레이 결과는 고객 만족도가 아니기 때문입니다.
3. **근거는 실제 계산 값만 넣어 주세요.** 표본 크기를 함께 적어 주세요.
4. `UX_UI`는 슬래시(`/`)가 아니라 언더바(`_`)입니다.

1번과 2번은 JSON Schema로 검사되지 않으므로 직접 확인해 주세요. 규칙을 어기면 Marketing Agent가 파일을 읽을 때 거부합니다.

## 6. 업로드 전 검증 (선택)

```python
import json, jsonschema   # pip install jsonschema

schema = json.load(open("customer_insight.schema.json", encoding="utf-8"))
result = json.load(open("customer_result.json", encoding="utf-8"))
jsonschema.validate(result, schema)          # 형식이 틀리면 ValidationError 발생

bad = [i["insight_id"] for i in result["insights"] if i["source_type"] == "ai" and i["marketing_eligible"]]
assert not bad, f"AI 인사이트는 marketing_eligible=false 여야 함: {bad}"
```

## 7. 업로드 예시

```python
import boto3, json

s3 = boto3.client("s3")              # AWS 프로필/역할로 인증하며, 키를 코드에 쓰지 않습니다.
body = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
date = result["generated_at"][:10]

s3.put_object(Bucket=BUCKET, Key=f"customer/history/{date}/{result['run_id']}.json",
              Body=body, ContentType="application/json; charset=utf-8")
if result["status"] == "success":
    s3.put_object(Bucket=BUCKET, Key="customer/latest.json",
                  Body=body, ContentType="application/json; charset=utf-8")
```

### 필요 권한 (Customer Agent 계정 `137604529564`)

버킷 쪽에서는 이미 이 계정에 `customer/` 경로의 쓰기·읽기·목록 조회와 `market/` 경로의 읽기·목록 조회를 허용해 두었습니다.
`market/`는 읽기 전용입니다(Market Agent 결과 참고용). 업로드에 사용할 IAM 사용자 또는 역할에 아래 정책을 붙여 주세요. 버킷 정책과 IAM 정책 양쪽에서 허용해야 업로드됩니다.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject"],
      "Resource": "arn:aws:s3:::depengs-gamepulse-analysis-021151941081/customer/*"
    },
    {
      "Effect": "Allow",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::depengs-gamepulse-analysis-021151941081/market/*"
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::depengs-gamepulse-analysis-021151941081",
      "Condition": {"StringLike": {"s3:prefix": ["customer/", "customer/*", "market/", "market/*"]}}
    }
  ]
}
```

연결 확인: `aws s3 ls s3://depengs-gamepulse-analysis-021151941081/customer/`. 아직 파일이 없으면 오류 없이 빈 결과가 나옵니다.
Market 결과 읽기: `aws s3 cp s3://depengs-gamepulse-analysis-021151941081/market/latest.json -`. 형식은 `market_insight.schema.json`과 같습니다.
업로드할 때 ACL 옵션(`--acl` 등)은 넣지 마세요. 버킷이 ACL을 사용하지 않도록 설정되어 있습니다.

## 8. 연동 동작

- Marketing Agent는 실행할 때마다 `customer/latest.json`을 읽습니다.
- 파일이 없으면 경고를 남기고 경쟁 게임 분석만으로 초안을 만듭니다.
- 마케팅 결과에는 사용한 인사이트가 `customer_agent:<insight_id>` 형태로 기록되어 근거를 추적할 수 있습니다.
- 규격이 바뀌면 `schema_version`을 올리고 사전에 공유합니다.
