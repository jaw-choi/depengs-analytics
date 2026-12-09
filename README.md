# Depengs GamePulse — Steam 시장 분석 & 트렌드 마케팅 Agent

출시 전 Steam PC 웨이브 디펜스 게임을 위한 로컬 MVP. 기존 AWS 게임 이벤트 수집 파이프라인은 변경하지 않는다.
두 Agent는 Python이 실행 순서를 제어하고 LLM이 VOC 분류·해석·콘텐츠 생성에 참여하는 **워크플로 기반 Agent**다.

```text
Steam API ──> Market Agent ──┐                     ┌─> Discord 리포트
Customer Agent(팀원) ─────────┼─> 공유 저장소(local/S3) ─> Trend Marketing Agent ─┼─> SNS 홍보 초안
Google Trends / YouTube ─────┘   customer/ market/ trends/ marketing/           └─> marketing/latest.json
```

## 1. 설치 (Windows PowerShell)

Python 3.10+ 권장.

```powershell
cd game-marketing-agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Linux/macOS는 `source .venv/bin/activate`, `cp .env.example .env`.

## 2. 데모와 테스트 (외부 호출 없음)

```bash
python main.py --demo
python -m pytest -q
```

- 데모는 가상 리뷰 18건, 트렌드 후보 2개, `examples/customer_insight.example.json`(팀원 결과 Mock)으로 전체 흐름을 실행한다.
- 실시간 조회·LLM·Discord·AWS 호출을 하지 않는다. 데모 분류는 단순 규칙 기반으로 실제 AI 성능이 아니다.
- 데모 결과는 `outputs/demo/`, 데모 저장소는 `outputs/demo/shared/`(S3에서는 `demo/` 접두사)로 실제 결과와 분리된다.
- 테스트는 Steam·Trends·LLM을 스텁으로, S3를 가짜 클라이언트/botocore Stubber로 대체해 live 경로까지 오프라인 검증한다.

## 3. 실제 실행

1. `config/game_info.json`: 실제 게임명, 검증된 기능(`verified_features`), CTA, 링크를 입력하고 `placeholder`를 false로 변경. 미확인 정보는 null/빈 값으로 유지.
2. `config/competitors.json`: 경쟁 후보 검토/교체 (기본 Rogue Tower, Kingdom Rush 5: Alliance TD, Bloons TD 6).
3. `.env`: LLM 인증 설정. 비밀값을 코드나 Git에 넣지 않는다.
4. 소량으로 연결 테스트 후 전체 분석.

```bash
python main.py --stage market --limit 20 --sample 5
python main.py --stage marketing
python main.py --limit 200 --sample 50 --language all --region KR
```

한국어 리뷰만 따로 보는 비교 실행: `python main.py --stage market --language koreana --limit 200 --sample 50`.
결과는 `outputs/market_insight_koreana.json`과 저장소 `market_koreana/latest.json`에 따로 저장되며, Marketing Agent가 읽는 `market/latest.json`은 바뀌지 않는다. `--language`는 `--stage market`에서만 쓸 수 있다.
`--language all-split`은 `config/review_sampling.json`의 `split_languages`(영어, 한국어, 중국어 간체·번체, 일본어)를 차례로 실행해 `market_<언어>/`에 각각 저장한다. 한 언어가 실패해도 나머지는 계속 실행하고, 마지막에 실패한 언어를 알려 준다. 중국어·일본어는 짧은 리뷰 기준이 10자다(`min_text_chars_by_language`).

Marketing 단계는 `--region`을 [config/region_languages.json](config/region_languages.json)으로 리뷰 언어에 매핑해(KR → koreana) 그 언어의 경쟁작 분석을 참고 자료로 LLM에 넘긴다. `market/latest.json`의 언어별 행과, 있으면 `market_<언어>/latest.json`(예: `--stage market --language koreana`로 미리 실행) 요약을 함께 쓴다. 이 자료는 ref로 인용할 수 없고, 해당 언어 분석이 없으면 경고만 남긴다.

| 옵션 | 설명 |
|---|---|
| `--stage all\|market\|marketing` | `marketing` 단독 실행 시 저장소의 `market/latest.json`을 읽는다 |
| `--demo` / `--cache` | 데모 / 수집 캐시 재사용(`data/raw`의 Steam 데이터, 저장소의 `trends/latest.json`). 캐시도 LLM은 호출 |
| `--storage local\|s3` | 결과 저장소 (기본: `STORAGE_BACKEND`, 없으면 local) |
| `--customer-file PATH` | 저장소 대신 지정 파일의 Customer Agent 결과 사용(스키마 검증) |
| `--send-discord` | 명시한 경우에만 Discord 리포트 전송 (데모/market 단독 실행 불가) |

LLM: OpenAI는 `OPENAI_API_KEY`; Ollama는 로컬 서버와 모델 준비 후 `LLM_PROVIDER=ollama`; Bedrock은 AWS 인증과 모델 접근 권한 확보 후 `LLM_PROVIDER=bedrock`. `LLM_MODEL`로 모델 지정.
YouTube API 키가 없으면 Google Trends만 시도한다. 트렌드 수집 실패 시 경고를 남기고 일반 장르 문구로 초안을 생성한다.

## 4. 공유 저장소 (local / S3)

```text
<root>/                       local: outputs/shared/   S3: s3://$GAMEPULSE_S3_BUCKET/$GAMEPULSE_S3_PREFIX/
├── customer/  latest.json  history/YYYY-MM-DD/<run_id>.json
├── market/    latest.json  history/...
├── trends/    latest.json  history/...
└── marketing/ latest.json  history/...
```

- 모든 실행은 `history/`에 저장되고, `status: success`인 결과만 `latest.json`을 갱신한다.
- 저장·조회 시 공통 스키마로 검증하며, `demo` 값이 저장 위치와 다르면 거부한다(가상/실제 데이터 혼합 방지).
- S3 사용:
  ```bash
  # .env: STORAGE_BACKEND=s3, GAMEPULSE_S3_BUCKET=<공통-분석-버킷>, (선택) GAMEPULSE_S3_PREFIX, AWS_REGION
  aws sts get-caller-identity          # 프로필/역할 인증 확인 (키를 .env에 쓰지 않음)
  python main.py --storage s3 --stage market --limit 20 --sample 5
  ```
- 코드는 버킷을 생성하거나 정책을 바꾸지 않는다. 버킷은 비공개(Block Public Access)·기본 암호화로 별도 구성한다.
- 최소 권한 예: 해당 접두사에 `s3:GetObject`, `s3:PutObject`, 버킷에 접두사 조건의 `s3:ListBucket`(없으면 객체가 없을 때 404 대신 403이 반환되어 오류로 처리됨).

## 5. 팀원 Customer Agent 연동

팀원은 아래 규격의 JSON을 `customer/latest.json`(S3 또는 local `outputs/shared/customer/latest.json`)에 저장한다.
예시: [examples/customer_insight.example.json](examples/customer_insight.example.json) (Mock, `demo: true`).

```bash
python -m tools.schemas validate customer path/to/customer.json   # 전달 전 검증
python main.py --stage marketing --customer-file path/to/customer.json
```

- 최상위: `schema_version`("1.0"), `agent_name`("customer_agent"), `generated_at`(타임존 포함 ISO 8601), `status`, `demo`, `data_sources`, `summary`, `metrics`(자유 형식), `insights`, `limitations`.
- insight: `insight_id`, `source_type`(human / ai / gameplay_telemetry / other), `category`(공통 VOC), `sentiment`(positive/negative/neutral), `finding`, `evidence`(1개 이상, `{type, value, description}`), `recommendation`, `marketing_eligible`.
- 사람 테스트는 `human`, AI 플레이 테스트는 `ai`로 반드시 구분한다. `ai`·경쟁사 인사이트는 `marketing_eligible: true`가 될 수 없다.
- 결과가 없으면 Marketing Agent는 경고를 남기고 경쟁사 가설만으로 초안을 생성한다. 실제 실행에 Mock(`demo: true`)을 넣으면 거부된다.

공통 VOC 카테고리: Difficulty, Balance, Strategy, Progression, Replayability, UX_UI, Performance, Content, Price, Other.

## 6. 공통 JSON 스키마

- 기준: [tools/schemas.py](tools/schemas.py) (Pydantic). 다른 저장소용 JSON Schema는 [schemas/](schemas/)에 있으며 `python -m tools.schemas export`로 재생성한다(테스트가 일치 여부 확인).
- JSON Schema 파일은 필드·타입·열거값을 검증한다. 교차 규칙(예: ai 인사이트의 marketing_eligible 금지, 인용 ref 추적)은 Pydantic 검증(`python -m tools.schemas validate`)에서만 적용된다.
- Marketing 결과(`marketing_report`)는 사용한 인사이트를 `used_insights`에 `ref`("<agent>:<insight_id>"), `source_agent`, `source_type`, `usage`(claim / hypothesis / targeting)로 기록한다. `claim`은 `marketing_eligible`인 사람 테스트 등만 가능하며, 경쟁사 인사이트는 가설로만 쓴다. 게시물은 `feature_refs`로 `game_info.verified_features`의 기능만 인용한다.

## 7. 키워드 점수

`Score = 관련성 × 0.5 + 트렌드 인기도 × 0.3 + 고객 니즈 적합성 × 0.2` — 가중치·임계값·상위 개수·트렌드 유효 시간은 [config/keyword_scoring.json](config/keyword_scoring.json)에서 변경한다(가중치 합 1).
인기도는 출처별 최대값 대비 0-100으로 정규화하며, 인기도가 없으면 임의 값을 만들지 않고 나머지 두 항목만 재가중한다(`score_note`에 기록). 부적절(`safe: false`)하거나 관련성이 낮은 후보, 원문에 없는 키워드는 제외한다.

## 8. 출력 파일

| 경로 | 내용 |
|---|---|
| data/raw/steam_games.json, steam_reviews.json, trends.json | 수집 원본 (Steam 개인 계정 ID 미수집) |
| data/processed/reviews.csv, classified_reviews.csv | 중복 제거 리뷰, VOC 다중 라벨 |
| outputs/market_insight.json | Market Agent 결과 (공통 규격) |
| outputs/marketing_report.json, sns_posts.json | 전략·키워드·채널별 초안 |
| outputs/shared/{customer,market,trends,marketing}/ | 공유 저장소(local backend) |

## 9. 데이터 및 분석 주의
- 최근 리뷰 표본 기준이며 표본 추천율은 전체 평점이 아니다. 플레이 시간과 추천의 상관은 인과가 아니다.
- VOC 표본은 20자 미만 짧은 리뷰를 빼고 게임별 비추천을 최소 10건까지 채운다(`config/review_sampling.json`). 그래서 VOC 빈도는 추천율이 아니다.
- VOC는 고정 seed 표본을 분석하며 다중 라벨이라 비율 합이 100%를 넘을 수 있다. 라벨은 사람 검증이 필요하다.
- 경쟁사 분석은 자사 게임의 검증된 강점이 아니라 마케팅 가설이다. AI 플레이 결과는 고객 만족도가 아니다.
- Google Trends 검색 급등과 YouTube 영상 인기도는 다른 신호다. 영상 제목에서 추출한 표현은 유행어 후보이며 검증 필요.
- LLM 출력은 JSON·근거 ID·인사이트 ref·기능 인덱스를 검증하지만 사실 검증을 대체하지 않는다. 모든 초안은 사람이 검토 후 게시한다.
- Steam·Trends·YouTube·LLM·S3 실제 호출은 키와 권한에 의존하며 이 저장소의 테스트는 스텁으로만 검증한다.

## 참고 문서
- Steam 리뷰: https://partner.steamgames.com/doc/webapi/IUserReviewsService (기존 appreviews 엔드포인트는 폐기됨)
- Google Trends: https://trends.google.com/trending?geo=KR
- YouTube videos.list: https://developers.google.com/youtube/v3/docs/videos/list
- 추후 EKS: 동일 CLI를 컨테이너로 패키징하고 Job/CronJob으로 실행, 저장소는 `STORAGE_BACKEND=s3` + IRSA 역할로 인증한다.
