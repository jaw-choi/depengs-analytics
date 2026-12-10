# Customer Agent: AWS 수집·분석·계약 JSON 전달

외부 전달 규격은 `contracts/customer_insight.schema.json`의 **1.0**입니다.
기존 내부 분석 규격 **1.1.0**과 별개입니다. 계약·스키마·예시는 제공된 원본을 그대로 복사했습니다.

## 실행

프로젝트 루트 `C:\Project-GGD`에서 실행합니다.

```powershell
python -m pip install -r analytics/customer/requirements.txt
python -m analytics.customer validate analytics/customer/contracts/customer_insight.example.json
python -m analytics.customer convert analytics/customer/fixtures/detail.mock.json --mode mock --output analytics/customer/output/customer_insight.mock.json
python -m analytics.customer validate analytics/customer/output/customer_insight.mock.json
python -m pytest analytics/customer/tests -q
```

`validate`와 `convert`는 네트워크·S3에 접근하지 않습니다. 출력은 UTF-8이며 검증 성공 후에만 원자적으로 교체합니다.
`--mode`는 필수입니다. Mock source를 production으로 변환하면 거부합니다.

## 입력과 변환

입력 envelope는 `detail`, `data_sources`, `summary`, `status`가 필요합니다.
`detail`은 기존 `analytics/marketing/marketing_brief.v1.1.json` 형식입니다.
실제 표본·데이터 없이 생성한 fixture의 모든 수치는 가상입니다.

- 상세 게임·맥락·커버리지·지표·설문·집단·근거·결측 정보를 `metrics` 아래 보존합니다.
- `detail.findings`는 외부 계약의 insight 형식으로 출처·근거가 명시되어 있어야 합니다.
  문자열이나 임의 형식의 관찰을 추정 변환하지 않고 검증 오류로 처리합니다.
- `marketing_hypotheses`는 Marketing Agent의 역할이므로 전달하지 않습니다.
- 개별 응답 메타데이터, 원본 응답, 수집 설정은 최종 metrics에 복사하지 않습니다.
- 요약·상태는 호출자가 명시합니다. 빈 템플릿에서 성공 상태나 인사이트를 만들어내지 않습니다.
- `demo=true`는 전체 실행이 Mock이라는 뜻입니다. `source_type=ai`는 AI 자동 플레이 출처라는 뜻이며,
  LLM이 사람 설문을 분석한 경우 출처는 계속 `human`입니다.

## 검증 범위

JSON Schema Draft 2020-12와 date-time FormatChecker에 더해 아래를 확인합니다.

- run_id 문자 제한, 공백 finding·summary, 인사이트 ID 중복, 유한한 JSON 숫자
- Customer 전용 출처(human, ai, gameplay_telemetry, other), 명시적 marketing_eligible
- AI 자동 플레이 인사이트의 marketing_eligible=false
- human·ai·telemetry 인사이트에 양의 정수 sample_size 근거
- metric 근거는 숫자이며, description이 `metrics.`로 시작하면 해당 경로 값과 일치
- Mock 소스는 demo=true, collected_at은 타임존이 있는 시각

`metrics.` 경로 검증은 프로젝트가 추가한 내부 규칙입니다. 제공된 원본 예시의 기존 description도 허용합니다.
이 검증은 수치 일관성을 검사할 뿐 실제 원본의 진실성, 사람/AI 출처의 진위,
홍보 적합성 판단까지 증명하지 않습니다. 이후 수집·집계·근거 생성 단계에서 보장해야 합니다.

## AWS 연결과 전달

```powershell
python -m analytics.customer check-aws --profile jae
```

이 명령은 STS, S3 목록, Athena 작업그룹, Glue 뷰를 읽기만 합니다.
목록 조회 성공은 쓰기 권한을 증명하지 않습니다. 현재 확인한 프로필은 관리자 사용자이므로
자동 운영용 최소 권한 역할을 별도로 적용하는 것이 다음 배포 단계입니다.
`contracts/customer_s3_iam_policy.json`은 최신 계약의 정책 사본이며 자동으로 연결하지 않습니다.

2026-12-09 확인 결과: 계정 137604529564 로그인·공통 버킷 customer/ 목록 조회·events_live 뷰 확인 성공.
`ggd-readonly` 작업그룹은 없고 `primary`만 있습니다. 기존 백엔드를 사용한 별도 연결 확인에서는
`primary`와 명시적인 결과 저장 위치로 실제 집계 SELECT를 실행했습니다.
작업그룹 기본값은 몰래 변경하지 않았습니다. 운영 전 제한 작업그룹을 준비해야 합니다.
기존 Athena 백엔드에 `GGD_ATHENA_RESULT_LOCATION` 옵션과 `query_execution_id` 반환을 추가했습니다.

현재 실제 운영 보고서는 아직 생성하지 않았습니다. `path/to/customer_result.json`은 실제 파일이 아닌
설명용 자리표시자이므로 그대로 실행하면 파일 없음 오류가 납니다.
먼저 현재 존재하는 Mock 파일을 로컬에서 검증합니다(업로드하지 않음):

```powershell
python -m analytics.customer validate analytics/customer/output/customer_insight.mock.json
```

- JSON 검증 → history 저장 → success인 경우에만 latest 갱신 순서입니다.
- partial·failed는 history만 저장합니다. history 저장 실패 시 latest를 갱신하지 않습니다.
- 동일 run_id의 history는 덮어쓰지 않습니다. latest 실패 시 오류를 반환하고 history는 남습니다.
- demo=true는 항상 demo/customer/로 분리하며 ACL 옵션을 보내지 않습니다.
- 계약의 현재 IAM 정책은 customer/*만 허용합니다. demo/customer/* 업로드 권한은 별도 확인 필요합니다.
- publish 함수는 작업 동시 실행의 순서 제어를 하지 않습니다. 예약 실행 전 단일 실행 잠금이 필요합니다.
- 이번 구현 검증에서 실제 업로드나 IAM 정책 변경은 수행하지 않았습니다.

## Google Forms 연결

### JSON 다운로드 없이 로그인 (권장)

일반 PowerShell 터미널에서 다음 명령을 실행합니다.

```powershell
python -m analytics.customer login-google
```

1. 데스크톱 OAuth 클라이언트 ID를 입력합니다.
2. 클라이언트 보안 비밀번호를 입력합니다. 화면에 표시되지 않으며 명령 인자로 받지 않습니다.
3. 자동으로 열린 브라우저에서 폼에 접근 가능한 Google 계정으로 로그인합니다.
4. 설문 정의·응답 읽기 권한 두 가지에 동의합니다.

클라이언트 설정은 메모리에서 구성하므로 다운로드한 JSON이 필요 없습니다.
PKCE와 127.0.0.1 루프백을 사용하며 5분 안에 완료하지 않으면 오류로 종료합니다.
토큰은 Windows에서 `%LOCALAPPDATA%\DepengsGamePulse\google\forms_token.json`에 저장됩니다.
이 토큰에는 refresh token과 클라이언트 비밀번호가 포함되며 저장소·로그에 복사하지 않습니다.
성공한 토큰만 저장하고 실패·취소 시 기존 토큰은 유지합니다.

이전 예시 경로를 환경변수에 설정했다면 지운 뒤 확인합니다.

```powershell
Remove-Item Env:GGD_GOOGLE_CREDENTIALS -ErrorAction SilentlyContinue
python -m analytics.customer check-forms --form-id 1uQsudh2tV33hwakdUx5IkbAbGuq4JSe88vQ9tv6riYQ
```

테스트 사용자 제한 오류가 나오면 Google Auth Platform의 대상 > 테스트 사용자에
로그인할 본인 계정을 등록해야 합니다. 잘못된 클라이언트나 비밀번호라면 해당 입력을 확인합니다.
로그인·권한 동의는 사용자가 직접 수행합니다. 비밀번호와 토큰을 채팅에 붙이지 않습니다.

연결된 Google Drive 플러그인 도구에는 Forms 응답 API가 없어 전용 읽기 전용 수집기를 구현했습니다.
`config/depengs.json`에 사용자가 제공한 새 폼의 API용 ID를 기록했습니다.
`config/survey_v2.public_snapshot.json`은 공개 문항 관찰본이며 API 질문 ID 매핑의 대체물이 아닙니다.

`D:\secure\google-forms-read-credentials.json`은 예시 경로이며,
환경 변수를 설정하는 것만으로 파일이 만들어지지는 않습니다.
실제 Google 인증 파일을 준비한 뒤 그 파일 경로를 **먼저** GGD_GOOGLE_CREDENTIALS에 설정하고
check-forms를 실행해야 합니다. 각 명령은 별도 줄에 입력하며 끝에 백슬래시를 붙이지 않습니다.
파일 존재 여부는 `Test-Path -LiteralPath $env:GGD_GOOGLE_CREDENTIALS`로 확인합니다.

Forms API를 활성화하고 폼에 접근할 수 있는 인증을 준비해야 합니다.
필요 scope는 forms.body.readonly와 forms.responses.readonly입니다.
기존 OAuth authorized-user 인증 파일 또는 폼 접근이 허용된 서비스 계정 인증 파일을 사용합니다.
Google Cloud에서 내려받은 OAuth 클라이언트 설정 JSON은 authorized-user 토큰과 다릅니다.
클라이언트 JSON만으로 check-forms가 로그인되는 것은 아니며 사용자 동의 로그인으로 토큰을 발급해야 합니다.
인증 파일·토큰은 프로젝트나 채팅에 저장하지 않고 로컬 별도 경로에서 참조합니다.
GGD_GOOGLE_CREDENTIALS, GOOGLE_APPLICATION_CREDENTIALS 또는 표준 로컬 gcloud ADC 경로를 지원합니다.

`FormsCollector`는 모든 페이지 수집, 응답 ID별 최신 수정 유지, formId 보완,
반복 페이지 토큰 방지, 수집 중 설문 revision 변경 검사를 수행합니다.
실패한 중간 결과를 정상 스냅샷으로 반환하지 않습니다.
CLI는 응답 본문을 출력하지 않고 연결 상태·응답 수만 표시합니다.
현재 로컬 OAuth 로그인이 연결되어 있으며 실제 폼 API 수집과 질문 ID 검증을 완료했습니다.

중복 튜토리얼 이유 문항·섹션을 통합한 현재 폼은 **33블록(본문 32 + 기록 1), 실제 섹션 13개**입니다.
그리드 행을 포함한 **54개 API questionId**를 `config/survey_v2_map.json`에 모두 매핑했습니다.
미완료 이유는 `4e727548` 하나이며 삭제한 `1f398756`은 활성 매핑에 없습니다.
완료·중간 스킵은 평가 후 공통 이유 문항으로, 처음부터 스킵·시작 못함은 평가를 건너뛰고 이유 문항으로 갑니다.
완료자는 ‘해당 없음(튜토리얼 완료)’을 단독 선택하고 이 응답은 미완료 이유의 분모에서 제외됩니다.
기록 항목은 테스트 ID·빌드 버전 통합 단답형 1개입니다. 독립 설문 버전 문항은 없습니다.
설문 정의 버전은 설정에 기록하고, 사용자 기재 빌드는 확인 전까지 미검증으로 유지해야 합니다.

## 실제 응답 정규화·집계

```powershell
python -m analytics.customer collect-survey --mode production
```

인증된 폼·전체 응답을 조회하고 ID/문구/선택지/구조가 검증된 매핑과 일치하는지 확인합니다.
질문 변경 시 임의로 새 문항을 추측하지 않고 오류로 종료합니다. revisionId만 달라진 것은 허용합니다.
설문 정의 버전은 `depengs-survey-v2.1`, 매핑 버전은 `depengs-survey-v2.1-map-v1`입니다.

실행별로 `output/survey/<run_id>/` 아래 파일을 생성합니다.

- `snapshot.json`: 수집 시점의 원본 스키마·응답. Git에서 제외됩니다.
- `normalized.json`: 응답별 상태·정규화 값·원문. 자유 응답과 통합 ID/빌드 원문은 여기에만 보관합니다.
- `aggregates.json`: 질문별 유효 수·결측·점수 분포·통계·선택지별 비율. 자유 응답은 건수만 집계합니다.
- `customer_insight.survey.json`: 외부 계약 1.0을 통과하는 설문 부분 보고서.
- `manifest.json`: 모든 파일 생성 후 마지막에 쓰는 완료 표시. 이 파일 없는 실행은 사용하지 않습니다.

이 설문 단독 명령은 보고서 상태를 `partial`로 생성하며 S3 업로드를 실행하지 않습니다.
통합 분석은 아래 AWS 워크플로를 사용합니다.
응답 0건도 성공적으로 수집하되 평균·비율은 null로 유지하고 가짜 인사이트를 만들지 않습니다.

테스트 응답 ID를 명시적으로 제외하거나 저장된 스냅샷을 재분석할 수 있습니다.

```powershell
python -m analytics.customer collect-survey --mode production --exclude-response-id TEST_RESPONSE_ID
python -m analytics.customer collect-survey --mode mock --snapshot analytics/customer/fixtures/survey_responses.mock.json
```

첫 명령의 TEST_RESPONSE_ID는 실제 확인한 테스트 응답 ID로 교체해야 하는 자리표시자입니다.
두 번째 명령의 fixture는 명시적으로 합성한 오프라인 데이터이며 폼에 제출하지 않았습니다.

정규화 규칙:

- `(formId, responseId)`별 마지막 제출 시각으로 수정 응답을 정리합니다. 동일 시각의 상충 응답은 거부합니다.
- 분기 대상 밖 결측은 not_shown, 대상 내 미응답은 unanswered, 부모 답변이 없으면 unknown입니다.
- 미사용·경험 없음·미청취는 not_experienced이며 0점·3점으로 바꾸지 않습니다.
- 완료자의 이유 문항은 not_applicable입니다. 완료 상태와 이유의 상충 선택은 invalid입니다.
- 숫자 웨이브는 양의 정수만 허용합니다. 임의 문자열에서 숫자만 추출하지 않습니다.
- 체크박스는 응답자당 선택지를 한 번만 세고 분모는 유효 응답 수입니다. 비율 합계는 100%를 넘을 수 있습니다.
- ‘없음’과 다른 항목을 함께 선택하면 invalid입니다. 기타 원문은 로컬에 두고 집계에는 __other__ 건수만 넣습니다.
- 부모 답변이 불명확한 조건부 응답은 원문을 보존하되 주요 점수 집계에서 제외합니다.
- Q9·Q16·Q22·Q26은 높은 점수가 긍정, Q13·Q14는 어려움, Q23은 화면 파악 어려움 방향입니다.
- 설문 응답 건수를 고유 참가자 수로 부르지 않으며 통합 테스트 ID/빌드를 자동으로 사람 식별에 쓰지 않습니다.

## AWS 통합 실행

EKS는 사용하지 않습니다. Step Functions가 고정된 Athena 집계 쿼리를 실행하고,
Lambda가 Forms 읽기·정규화, Amazon Bedrock Nova Lite 분석, 계약 검증·S3 전달을 수행합니다.
Python은 Lambda 내부 구현이며 분석할 때 PC에서 계속 실행해 둘 필요가 없습니다.
기존 MCP는 시작·상태 조회 창구입니다. 예약 실행은 아래 "1시간마다 자동 전달"을 참고합니다.

```text
MCP → Step Functions → Athena(8개 집계) → Lambda(Forms 수집)
                    → Lambda(Bedrock 분석·계약 검증) → S3 customer/history + customer/latest.json
```

최초 배포 또는 코드 갱신은 프로젝트 루트에서 실행합니다. `--apply`가 없으면 템플릿 검증만 합니다.
Docker, AWS 프로필 `jae`, 로컬 Google 로그인 토큰이 필요합니다.

```powershell
python -m analytics.customer.infra.deploy --profile jae --apply
```

배포기는 CloudFormation으로 ECR·비공개 S3·Secrets Manager·DynamoDB 잠금·Athena 작업그룹·Lambda·Step Functions를 구성합니다.
Google 토큰은 Secrets Manager에 직접 저장하며 이미지·템플릿·실행 입력에 포함하지 않습니다.
로컬 배포 참조는 Git에서 제외된 `output/deployment.json`에 저장합니다.
Google 재로그인 시 이 명령으로 클라우드 토큰도 갱신합니다.

```powershell
python -m analytics.customer start-analysis --start-date 2026-12-07 --end-date 2026-12-09
```

기본값은 비공개 작업 버킷에만 결과를 저장합니다. 마케팅 공용 버킷 전달은 같은 명령에 `--publish`를 추가합니다.
반환되는 실제 `execution_arn`으로 `get-analysis --execution-arn`을 실행하면 상태와 완료 보고서를 확인합니다.
MCP 도구 `start_customer_analysis(start_date, end_date, publish=False)`와
`get_customer_analysis(execution_arn, include_report=True)`도 같은 기능을 제공합니다.
도구 실행용 IAM 예시는 `infra/mcp_client_policy.json`이며 읽기 전용 Athena 권한과 별도로 적용해야 합니다.

분석 규칙:

- 입력 날짜는 한국 시간의 양 끝 포함 날짜이며 최대 31일입니다. 오늘은 수집 시각까지만 포함합니다.
- 개발 버전(`test`, `*-dev`)을 제외합니다. 판 ID별 시작·종료 이벤트를 정리하여 같은 기간의 시작 판에 연결합니다.
- 늦게 도착한 이벤트를 위해 도착 파티션은 시작 하루 전부터 수집일까지 조회합니다. 이벤트 시각 필터도 적용합니다.
- 설치·세션·판·설문 응답의 단위를 구분합니다. 개인별 연결 키가 없어 행동과 설문을 사람 단위로 연결하지 않습니다.
- 설문에는 자동 테스트 응답 표식이 없으므로 클라우드 분석은 테스트 응답을 자동 제외하지 않습니다. 실제 응답 수집 전 테스트 응답을 정리해야 합니다.
- **해석은 코드가 정합니다(2026-12-09 변경, `score-rules-v1`).** 첫 실행에서 숫자는 맞지만 AI가 점수 방향을 반대로 해석한
  문제(예: '높을수록 어려움' 1점을 "어렵다")가 있어, 점수·플레이 기록의 문장과 긍정/부정 판단을 `insight_ai.assess_score` 고정 규칙으로 바꿨습니다.
  - 5점 척도 평균 4.0 이상 높음, 2.5 미만 낮음, 그 사이 보통. 문항 방향(`higher_is_more_positive` 등)은 매핑 설정을 따릅니다.
  - 유효 응답 2건 미만은 "표본 부족·참고용"으로 표시하고 감정 값을 neutral로 둡니다(2026-12-10 플테 키 10개라 5→2).
  - 만족·동의 문항은 평균 3.5 이상을 긍정으로 판정합니다(난이도 문항은 4.0 이상 높음). 2026-12-10 완화.
  - `marketing_eligible=true`(2026-12-10 완화): 실제 플테 기간의 사람 설문 점수 중 **부정적이 아닌 모든 항목**(응답 1건 이상, 보통·난이도 포함)과
    AI가 긍정으로 분류한 자유 응답 주제. 부정적 결과·플레이 기록·플테 전 데이터는 false. 홍보 문구에는 점수와 응답 수를 함께 표기하고
    보통 수준을 긍정적이라고 과장하지 않습니다.
  - 그만두기는 원인을 알 수 없어 난이도 근거로 쓰지 않는다고 문장에 명시합니다.
- **AI(Bedrock)는 자유 응답 주제 분류만 합니다.** 숫자나 "플레이어들은/대부분" 같은 일반화가 들어간 AI 문장은 버립니다.
  AI 요약 문장은 플테 기간이면서 응답 2건 이상일 때만 코드 요약 뒤에 붙입니다. AI 호출·검증이 실패해도 코드 인사이트는 유지하고 한계에 기록합니다.
- **내부 테스트 표시:** `config/depengs.json`의 `playtest.start_date`(2026-12-10) 이전 기간은 `[내부 테스트]`, 걸친 기간은 `[플테 전 데이터 포함]`을
  모든 인사이트와 요약 앞에 붙이고 `analysis_context.data_origin`에 기록합니다.
- 회귀 테스트 `tests/test_interpretation.py`가 첫 실행의 잘못된 해석을 그대로 재현해 통과하지 못하는지 확인합니다.
- 해석 규칙이나 근거 검증 실패는 `partial`이며 빈 인사이트를 반환합니다. 설문 0건이어도 로그 근거 분석은 가능하며 만족도는 추정하지 않습니다.
- AI 주제 분류 인사이트는 긍정 주제만 `marketing_eligible=true`이며, 그 외는 내부 판단·추가 실험 계획에만 씁니다.
- `success`만 공용 `customer/latest.json`을 갱신합니다. `partial`·`failed`는 이력만 남깁니다.
- 원본 설문·분석 중간물은 비공개 작업 버킷에 90일, Athena 결과는 14일, Lambda 로그는 7일 보관합니다.
- 워크플로는 15분 제한, 실행 잠금은 20분 만료입니다. 강제 중단 후에는 잠금 만료까지 기다립니다.

### 1시간마다 자동 전달 (2026-12-10 추가)

- EventBridge Scheduler `depengs-customer-hourly`가 **매시 5분(한국 시간)** 에 워크플로를 시작합니다.
- 입력: `{"start_date": ScheduleStartDate(기본 2026-12-09), "end_date": "today", "publish": true}`.
  `today`는 실행 시점의 한국 날짜로 바뀌고, 기간이 31일을 넘으면 최근 31일만 씁니다(직접 입력한 날짜는 바꾸지 않음).
- 누적 기간 전체 응답으로 다시 계산하므로 `marketing_eligible`은 매시간 최신 응답 기준으로 바뀔 수 있습니다.
- 성공(`success`)일 때만 `customer/latest.json`을 갱신하고, 실패·부분 결과는 이력만 남깁니다. 실행 잠금으로 겹치지 않습니다.
- 스케줄 역할은 이 워크플로 시작(`states:StartExecution`) 권한만 가집니다.
- 끄기: CloudFormation 스택 매개변수 `ScheduleState=DISABLED`로 업데이트하거나 콘솔의 EventBridge > 일정에서 비활성화합니다.
  날짜를 바꾸려면 `ScheduleStartDate`를 변경합니다.
- 비용: 하루 24회 실행분의 Lambda·Athena·Step Functions·Bedrock 사용료(소액)가 발생합니다.

상시 서버나 클러스터는 없지만 Secrets Manager·ECR·S3 보관료와 Athena·Lambda·Step Functions·Bedrock 사용료가 발생합니다.
예약 수집·증분 데이터베이스·사람이 홍보 근거를 승인하는 화면은 현재 범위에 포함하지 않습니다.

AWS 권한 참고: [Step Functions와 Athena 연동](https://docs.aws.amazon.com/step-functions/latest/dg/connect-athena.html).
