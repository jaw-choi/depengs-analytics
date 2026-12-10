# Depengs GamePulse — Steam VOC 및 트렌드 데이터 기반 AI 마케팅 자동화
작성일: 2026-12-09 | 목표: 이틀 내 로컬 MVP

## 1. 프로젝트 배경 및 범위
출시 전 Steam PC 웨이브 디펜스 게임의 고객 데이터 부족을 경쟁 게임 공개 리뷰와 최신 트렌드로 보완하고, 분석 근거를 활용한 출시 마케팅 콘텐츠를 생성한다.

- 담당: Market Intelligence Agent, Trend Marketing Agent.
- 팀원 담당: 사람/AI 플레이 테스트 및 고객 행동·VOC 분석. 사람의 만족도와 AI 자동 플레이 성능은 구분한다.
- 기존 AWS API Gateway → Lambda → DynamoDB / Firehose → S3 → Glue → Athena 수집 파이프라인은 그대로 유지한다.
- 고객 분석 결과는 선택적 JSON으로 연동한다. 현 단계에서 Athena 접근 권한이나 기존 리소스 수정은 필요 없다.
- EKS/ECR/Grafana는 로컬 완성 이후 선택적으로 비교·배포한다. 팀 실습의 컨테이너 전환 필수 요건은 별도로 검토한다.

## 2. 아키텍처

### 2.1 개요
```mermaid
flowchart LR
    subgraph SRC["📥 데이터 소스"]
        A["🎮 <b>Steam</b><br/>경쟁작 리뷰 · 상점 설명"]:::src
        B["🧪 <b>Playtest</b><br/>고객 행동 · VOC"]:::src
        C["▶️ <b>YouTube</b><br/>인기 영상 제목 · 댓글"]:::src
    end

    subgraph AG["🤖 AI 에이전트"]
        D["<b>Market Intelligence</b><br/>경쟁작 VOC · 언어별 분석"]:::market
        E["<b>Customer Insight</b><br/>플레이테스트 분석 · 팀원"]:::customer
        F["<b>Trend Marketing ①</b><br/>트렌드 · 유행 표현 수집"]:::trend
    end

    S3[("☁️ <b>Amazon S3</b> · 비공개<br/><br/>market/ · market_언어/<br/>customer/<br/>trends/<br/>marketing/")]:::store

    GI["📄 <b>자사 게임 정보</b><br/>검증된 기능만"]:::info
    K["<b>Trend Marketing ②</b><br/>전략 · SNS 초안 생성<br/>규칙 검증 · 재작성"]:::trend

    subgraph DC["💬 Discord · 관리자 검토"]
        J1["📊 #시장분석"]:::discord
        J2["🧑‍🤝‍🧑 #고객분석"]:::discord
        J3["🔥 #트렌드"]:::discord
        J4["📝 #홍보초안<br/>Instagram · X · Steam"]:::discord
    end

    A --> D
    B --> E
    C --> F
    D -- 저장 --> S3
    E -- 업로드 --> S3
    F -- 저장 --> S3
    S3 -- 시장 · 고객 분석 --> K
    GI --> K
    K -- 초안 저장 --> S3
    S3 -- market --> J1
    S3 -- customer --> J2
    S3 -- trends --> J3
    S3 -- marketing --> J4

    classDef src fill:#f8fafc,stroke:#94a3b8,color:#0f172a
    classDef market fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    classDef customer fill:#ccfbf1,stroke:#0d9488,color:#134e4a
    classDef trend fill:#f3e8ff,stroke:#9333ea,color:#581c87
    classDef store fill:#ffedd5,stroke:#ea580c,stroke-width:3px,color:#7c2d12
    classDef info fill:#f3f4f6,stroke:#6b7280,stroke-dasharray:4 3,color:#111827
    classDef discord fill:#e0e7ff,stroke:#4f46e5,color:#312e81
    style SRC fill:transparent,stroke:#cbd5e1
    style AG fill:transparent,stroke:#cbd5e1
    style DC fill:transparent,stroke:#a5b4fc
```

- Trend Marketing Agent 한 번 실행 안에서 트렌드 수집 → 키워드·유행 표현 평가 → 초안 생성이 이어진다. 트렌드 결과는 `trends/`, 네이버 참고 글(포스팅 초안 참고용)은 `references/`, 전략과 초안은 `marketing/`에 따로 저장한다(`agents/marketing_agent.py`, `tools/reference_posts.py`).
- 초안은 S3의 `market/`·`market_<언어>/`(지역 KR이면 `market_koreana`)와 `customer/`를 읽고, 자사 게임 정보(`config/game_info.json`)의 검증된 기능만 인용한다.
- Customer Insight Agent는 팀원이 운영하며 `customer/`에 결과를 올린다. 이 저장소는 읽기만 한다.
- Discord는 S3에 저장된 결과 4종을 채널 4개로 보낸다(`tools/discord_sender.py`의 `deliver_report`). 전송은 에이전트와 분리된 단계로, 초안의 `inputs`에 기록된 run ID로 시장·고객·트렌드·지역 시장 결과를 저장소 history에서 읽어 초안을 만들 때 쓴 데이터와 같은 데이터를 보낸다. `--send-discord`(생성 직후)와 `--stage discord`(검토 후)가 같은 경로를 쓰며, 입력 run을 찾지 못하면 다른 결과를 섞지 않고 전송을 멈춘다. 초안에 쓰이지 않은 언어별 결과만 참고 비교용으로 최신 결과를 쓴다. SNS 홍보 초안은 #홍보초안 채널로만 받고, SNS에 자동 게시하지 않는다.

### 2.2 상세 흐름
```mermaid
flowchart LR
    subgraph SRC[외부 데이터]
        STEAM[Steam 게임 정보·리뷰<br/>경쟁작 3종]
        YT[YouTube 인기 영상 제목 · 장르 검색 영상 댓글<br/>KR, 타워 디펜스 등]
        GI[자사 게임 정보<br/>config/game_info.json]
    end

    subgraph MA[Agent 01 · Market Intelligence]
        M1[리뷰 수집·정제<br/>중복 제거]
        M2[Python 통계<br/>추천율·플레이 시간]
        M3[VOC 표본 추출<br/>LLM 다중 라벨 분류]
        M4[시장 가설 생성<br/>근거 리뷰 ID 검증]
        M1 --> M2 --> M4
        M1 --> M3 --> M4
    end

    subgraph S3[S3 결과 저장소]
        SM[market/]
        SC[customer/]
        ST[trends/]
        SK[marketing/]
    end

    subgraph TA[Agent 02 · Trend Marketing]
        T1[트렌드 수집<br/>유행 표현 후보 추출]
        T2[LLM 키워드 평가<br/>관련성·인기도·고객 니즈]
        T3[LLM 홍보 초안 생성<br/>규칙 검증·재작성]
        T1 --> T2 --> T3
    end

    CA[팀원 Customer Agent]

    subgraph DC[Discord 채널]
        D1["#시장분석"]
        D2["#고객분석"]
        D3["#트렌드"]
        D4["#홍보초안<br/>Instagram·X·Steam"]
    end

    STEAM --> M1
    M4 --> SM
    CA -. 선택 .-> SC
    YT --> T1
    T1 --> ST
    SM --> T2
    SC -.-> T2
    GI --> T2
    GI --> T3
    T3 --> SK
    SM --> D1
    SC --> D2
    ST --> D3
    SK --> D4
```

- S3에는 Agent별 결과(market, customer, trends, references, marketing)가 `latest.json`과 실행 이력으로 쌓인다. 기본값은 로컬 `outputs/shared`이며 `STORAGE_BACKEND=s3`일 때 S3를 쓴다.
- 홍보 초안과 분석 리포트는 모두 Discord 채널로 받아 담당자가 검토한다. SNS에 자동 게시하지 않는다.
- 같은 실행 안에서는 Market 결과를 메모리로 바로 넘기고, 단계를 나눠 실행할 때 S3에서 읽는다. 로컬 `outputs/`에도 사본이 남는다.

Agent 간 결과는 공통 저장소(`tools/s3_storage.py`)로 주고받는다. 레이아웃은 로컬과 S3가 같다: `<prefix>/<namespace>/latest.json`(최근 성공 결과)과 `<prefix>/<namespace>/history/YYYY-MM-DD/<run_id>.json`(전체 실행 이력). namespace는 customer, market, trends, references, marketing, 언어별 실행 시 market_<언어>. 데모 데이터는 `demo/` 접두사로 분리한다. 버킷은 `GAMEPULSE_S3_BUCKET`·`GAMEPULSE_S3_PREFIX`로 지정하고, 인증은 AWS 프로필/역할을 쓰며 코드가 버킷을 만들거나 정책을 바꾸지 않는다.

하나의 Python 프로젝트에서 두 Agent를 순서대로 실행한다. 수집 및 수치 계산은 일반 함수로 수행하고, LLM은 분류·해석·생성에 사용한다. 이번 제공 코드는 프레임워크 없는 고정 워크플로 기반이며, 추후 Strands Agents의 tool calling으로 확장 가능하다.

## 3. Agent 01 — Market Intelligence

### 3.1 분석 질문
- 유사 웨이브 디펜스 게임은 어떤 기능을 홍보하는가?
- 실제 리뷰의 선호와 불만은 무엇이며 홍보 메시지와 일치하는가?
- 플레이 경험에 따라 추천 여부가 달라지는가?
- 자사 게임에 적용하거나 검증할 시장 기회는 무엇인가?

### 3.2 경쟁 게임 후보
| 게임 | Steam App ID | 분석 포인트 |
|---|---:|---|
| Rogue Tower | 1843760 | 로그라이크 성장 선택, 확장형 디펜스 |
| Kingdom Rush 5: Alliance TD | 2849080 | 스테이지형 캐주얼 디펜스, 영웅·업그레이드 |
| Bloons TD 6 | 960090 | 캐주얼 TD 대표작, 장기 콘텐츠 |

자사 게임의 실제 상세 특징이 미제공된 상태라 초기 후보로 선정했다. 향후 게임 소개에 맞게 교체한다.

### 3.3 수집 설계
| 데이터 | 필드 | 방법 |
|---|---|---|
| 게임 정보 | app_id, 게임명, 설명, 장르, 가격, 출시일 | Steam Store appdetails(미문서화) |
| 사용자 리뷰 | review_id, 본문, 추천 여부, 작성 시점의 플레이 시간, 언어, 유용성 | Steamworks User Reviews API |
| 수집 메타데이터 | 출처 URL, 수집 날짜, 필터 | 재현성 관리 |

목표: 3개 × 200건 = 최대 600건, 영어 리뷰 중심, 최근 리뷰 동일 조건 수집. 페이지 커서 이용, 중복 ID 제거, 요청 시간 제한 및 재시도. 리뷰 작성자의 Steam ID는 수집하지 않는다.
VOC 분류는 게임별 최대 50건을 고정 seed로 표본 추출해 최대 150건 분석한다. 리뷰가 부족하면 실제 확보 수량을 표기한다.

표본 규칙(`config/review_sampling.json`): 글자·숫자가 `min_text_chars`(기본 20)자 미만인 짧은 리뷰는 VOC 표본에서 제외하고(통계에는 포함), 게임별 비추천 리뷰를 `min_negative_per_game`(기본 10)건까지 채운다. 단, 실제 비추천 수와 그 게임 표본의 절반을 넘지 않는다. 게임별 제외·교체 건수는 `metrics.sampling`에 기록한다. 중국어·일본어는 `min_text_chars_by_language`로 10자를 쓴다.

LLM 응답 검증: 분류 응답에서 리뷰 ID가 빠지거나 지어낸 ID가 있으면 그 묶음을 한 번 다시 요청한다. 그래도 맞지 않으면 지어낸 ID의 라벨은 버리고, 처리되지 않은 리뷰 ID를 `metrics.voc_label_quality`에 남긴다. 시장 가설은 표본에 없는 근거 ID를 버리고, 유효한 근거가 없거나 목록 밖 카테고리를 쓴 가설은 통째로 버린 뒤 건수를 `metrics.hypothesis_quality`에 남긴다. 비추천을 일부러 더 뽑으므로 VOC 빈도는 추천율로 해석하지 않는다.

### 3.4 정량 분석 및 VOC
| 분석 | 방법 | 계산 | 결과 위치 |
|---|---|---|---|
| 표본 추천 비율 | 추천 리뷰 수 / 유효 리뷰 수 | Python | `metrics.statistics[].recommendation_pct` |
| 플레이 시간 | 중앙값 및 결측 건수 | Python | `median_playtime_minutes`, `playtime_missing_n` |
| 플레이 시간별 추천 | 1h 미만, 1~5h, 5~20h, 20h 이상 (10건 미만 구간은 `small_sample`) | Python 수치 + LLM 해석 | `playtime_groups`, `metrics.playtime_findings` |
| VOC 빈도 | 카테고리×감성별 중복 제거된 언급 리뷰 수 | Python | `metrics.voc_summary`, `voc_by_game`, `mkt-<app>-…` 인사이트 |
| 홍보 포지셔닝 | 설명의 강조점과 실제 VOC 비교 (match/partial/mismatch, 근거 리뷰 ID) | LLM | `metrics.positioning` |
| 시장 기회 | 근거 리뷰 ID 및 검증 가설, depengs 기능 연결 | LLM | `mkt-hyp-…` 인사이트 (`recommendation`에 `[depengs 연결]`·`[검증]`) |

LLM 종합 단계(포지셔닝·플레이 시간 해석·시장 기회)는 `config/market_analysis.json`의 모델(OpenAI는 gpt-4.1)을 쓰고, VOC 분류는 기본 모델을 쓴다. LLM에는 게임마다 리뷰 16건(비추천 절반)을 근거 후보로 주며, 표본에 없는 리뷰 ID는 버린다.

VOC 분류 카테고리: Difficulty, Balance, Strategy, Progression, Replayability, UX_UI, Performance, Content, Price, Other (config/voc_categories.json, tools/schemas.py).
한 리뷰에 여러 카테고리와 감성을 부여하는 속성 기반 감성 분석(ABSA)을 적용한다. 긍정/부정/중립 구분. LLM이 제공하지 않은 리뷰 ID를 만들지 않도록 검증한다.

표본 추천율은 전체 게임 평가나 시장 점유율이 아니고, 플레이 시간과 만족도의 관계는 인과가 아니다. 다중 라벨 합계는 표본 수를 초과할 수 있다.

### 3.5 결과물
- data/raw/steam_games.json, steam_reviews.json
- data/processed/reviews.csv, classified_reviews.csv
- outputs/market_insight.json: 표본 크기, 게임별 통계, VOC 빈도, 근거 리뷰 ID, 포지셔닝·시장 기회, 한계
- 예시 가설: 경쟁 게임에서 초반 진입 장벽 불만이 반복적으로 발견되면 우리 게임 튜토리얼을 검증할 기회가 있다. 우리 게임이 실제로 문제를 해결했다고 단정하지 않는다.

## 4. Agent 02 — Trend Marketing
### 4.1 입력·출력
입력: 저장소(local/S3)의 market/latest.json, customer/latest.json(팀원 Customer Agent), trends 수집 결과, config/game_info.json. 출력: marketing/latest.json (사용 인사이트 ref·출처 기록, 공통 규격은 schemas/ 참조).
출력: outputs/marketing_report.json(선정 근거 및 전략), sns_posts.json(Instagram, X, Steam 초안).

### 4.2 트렌드 수집
| 소스 | 데이터 | 구현 |
|---|---|---|
| Google Trends Trending Now | 최근 급상승 검색어 | **사용 안 함**: 뉴스·사건 키워드 위주라 게임 홍보와 무관. `config/trend_sources.json`의 `google_trends`로 다시 켤 수 있음 |
| YouTube Data API | 게임 인기 영상 제목 | videos.list, mostPopular, regionCode, category 20 |
| YouTube Data API | 유행 표현 원자료(장르 검색 영상 제목·댓글) | search.list(q, order=viewCount, publishedAfter), videos.list, commentThreads.list |
| 추가 확장 | 댓글, 밈, 네이버 데이터랩 | 시간 여유 시 |

인기 검색어와 실제 유행어를 구분한다. 영상 제목에서 추출한 표현은 후보일 뿐이며 유행어로 확정하지 않는다. 수집 시점, 지역(KR 기본), 출처 URL, 원본 인기도를 저장한다. RSS 실패 시 경고를 기록하고 검증된 실제 데이터를 캐시로 입력한다. 48시간 이상 지난 수집 후보는 제외한다.

### 4.3 키워드 평가
Score = 0.5 × 관련성 + 0.3 × 인기도 + 0.2 × 고객 니즈 적합성.

- 관련성과 고객 니즈는 LLM 평가값이다(객관적 고객 선호도 측정값이 아님).
- 인기도는 출처별 최대값 기준 정규화한 대리지표. 검색량과 영상 조회량은 동일하지 않다.
- 누락 인기도는 임의 생성하지 않고 나머지 가중치를 재정규화한다.
- 관련성 60점 미만 제외, 종합 70점 이상 상위 5개 채택.
- 정치·재난·혐오·논란·게임 무관 표현 제외.
- 원본 데이터의 부분 문자열만 후보로 인정, 출처 ID 추적.
- 적합한 후보가 없으면 일반 장르 해시태그 사용; 최신 유행이라고 표시하지 않는다.
- 가중치는 초기 설계값이며 추후 성과 검증으로 개선.

### 4.4 마케팅 콘텐츠 생성
| 채널 | 내용 |
|---|---|
| Instagram | 흥미 유발 문구 + 장르·트렌드 해시태그 |
| X | 짧은 질문/후킹 표현 |
| Steam | 실제 기능 중심 상점 설명 |
| Discord | 시장 인사이트 + 홍보 전략 + 초안 |

자사 게임 정보에 실제 있는 기능만 광고한다. 출시일·추천율·멀티플레이 등 미확인 사실은 만들지 않는다. 위시리스트 CTA는 실제 상점 페이지가 있을 때만 사용한다. SNS 자동 공개 게시 대신 담당자 검토용 초안을 생성한다. Discord 발송은 실행 플래그로 명시적으로 활성화한다.

## 5. 기술 스택 및 폴더
- Python 3.10+, 표준 라이브러리 HTTP/CSV/JSON 및 통계; Pandas는 EDA 확장용
- LLM: OpenAI API / Ollama / Amazon Bedrock 선택
- dotenv: 환경변수 로딩, boto3: S3 저장소 또는 Bedrock을 사용할 때만
- 워크플로 기반 Agent 클래스 2개, 입력·출력 검증
- 결과 저장소: 로컬 JSON/CSV 또는 Amazon S3(공통 분석 버킷), Discord Webhook, unittest
- 후순위: Streamlit, Strands Tool calling, Docker, ECR, EKS, Grafana

```text
analytics/marketing/agent/
├── agents/
│   ├── market_agent.py
│   └── marketing_agent.py
├── tools/
│   ├── steam_collector.py
│   ├── trend_collector.py
│   ├── review_analyzer.py
│   ├── keyword_ranker.py
│   ├── discord_sender.py
│   ├── s3_storage.py
│   ├── common.py
│   ├── llm.py
│   └── demo.py
├── prompts/
│   ├── market_prompt.txt
│   └── marketing_prompt.txt
├── config/
│   ├── competitors.json
│   ├── game_info.json
│   └── voc_categories.json
├── data/
│   ├── raw/
│   ├── processed/
│   └── demo/
├── outputs/
│   ├── market_insight.json
│   ├── marketing_report.json
│   ├── sns_posts.json
│   └── demo/
├── tests/
├── main.py
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

## 6. 2일 구현 계획 (14시간 가정)
| Day | 작업 | 시간 |
|---|---|---:|
| 1 | 경쟁 후보 선정 및 Steam 수집 검증 | 1h |
| 1 | 데이터 정제, EDA | 1h |
| 1 | 정량 분석 | 1.5h |
| 1 | VOC 분류와 수동 라벨 검증 | 2h |
| 1 | 시장 인사이트 생성 및 JSON 검증 | 1.5h |
| 2 | 트렌드 수집 및 실패 대비 | 1.5h |
| 2 | 키워드 평가 | 1h |
| 2 | 마케팅 Agent 실제 기능 검증 | 1.5h |
| 2 | 연동 및 Discord 테스트 | 1h |
| 2 | 성능·품질 평가 | 1h |
| 2 | 결과 정리/시각화 | 1h |

## 7. 평가 지표
| 평가 | 산출 방식 |
|---|---|
| 수집 성공률 | 유효 수집 건수 / 목표 건수 |
| 중복률 | 중복 리뷰 ID / 수집 리뷰 |
| VOC 정확도 | 수동 라벨링 50개 표본, 다중 라벨 micro/macro F1 |
| 근거 추적률 | 근거 ID가 원본과 일치하는 인사이트 / 전체 |
| 키워드 적합성 | 사람이 타깃·게임 관련성을 기준으로 평가 |
| 홍보 사실 일치율 | 게임 기능/CTA 기준 사실 검증 |
| 실행 시간 및 비용 | 데이터 수집, LLM 분석, 생성 단계별 측정 |
| 운영 안정성 | 재실행, API 오류, 빈 결과, 캐시 검증 |

실제 광고를 게시하지 않는다면 CTR/전환율 개선을 성과로 주장하지 않는다.
제공 코드에서 확인한 것은 오프라인 가상 데이터 흐름 및 단위 테스트이며, 실제 리뷰 수집·LLM 호출·외부 발송 검증은 사용자의 환경에서 진행해야 한다.

## 8. 이후 EKS 확장
동일 코드에 Dockerfile을 추가 → ECR → EKS Job/CronJob.
API 키를 이미지에 포함하지 않고 안전한 환경변수/Secrets 주입 사용. 출력 파일은 S3/PVC로 지속화.
Grafana는 실행 성공률, 처리 시간, 오류, 자원 사용량을 운영 지표로 확인한다. 로컬과 EKS를 동일 데이터·모델·설정으로 비교하며 외부 API 지연을 별도 측정한다.

## 9. 참고 자료
- Steamworks User Reviews: https://partner.steamgames.com/doc/store/getreviews
- Google Trends: https://trends.google.com/trending?geo=KR
- Google Trends 안내: https://developers.google.com/search/docs/monitor-debug/trends-start
- YouTube Data API: https://developers.google.com/youtube/v3/docs/videos/list
- Rogue Tower: https://store.steampowered.com/app/1843760/
- Kingdom Rush 5: Alliance TD: https://store.steampowered.com/app/2849080/
- Bloons TD 6: https://store.steampowered.com/app/960090/
