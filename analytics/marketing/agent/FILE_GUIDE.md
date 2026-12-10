# 파일별 안내

이 문서는 프로젝트에 포함된 각 파일의 역할을 설명합니다. JSON과 CSV는 데이터 형식 특성상 파일 내부에 주석을 넣지 않고, 여기에서 파일별 설명을 제공합니다. `data/demo`와 `outputs/demo`는 데모 실행에 사용하는 입력 및 결과 예시이며, 루트의 `data`와 `outputs`는 일반 실행 데이터와 결과를 둡니다.

## 루트

- `README.md` — 설치, 실행 방법, 주요 설정과 사용 시 주의사항을 안내하는 시작 문서입니다.
- `DESIGN.md` — 프로젝트 목표, 에이전트 구성, 데이터 흐름, 분석 기준과 향후 확장 방향을 기록한 설계 문서입니다.
- `RUNBOOK.md` — 실행 순서, 실험 기록(트렌드·유행 표현 튜닝 결과), 오류·경고 메시지별 원인과 해결 방법을 정리한 운영 문서입니다.
- `main.py` — 명령행 인자와 실행 단계를 처리하고 수집·분석·마케팅 에이전트를 연결하는 프로그램 진입점입니다.
- `requirements.txt` — 프로젝트 실행에 필요한 Python 패키지 목록입니다.
- `.env.example` — API 키, LLM 공급자 등 환경 변수를 설정할 때 참고하는 예제입니다. 실제 비밀값은 `.env`에 두고 공유하지 않습니다.
- `.gitignore` — Git이 가상환경, 비밀 설정, 캐시 등 버전 관리에서 제외할 파일을 지정합니다.

## 에이전트 (`agents/`)

- `agents/__init__.py` — `agents` 디렉터리를 Python 패키지로 인식시키는 초기화 파일입니다.
- `agents/market_agent.py` — 수집·분류한 경쟁 게임 리뷰와 통계를 종합해 시장 분석 인사이트를 만듭니다.
- `agents/marketing_agent.py` — 시장 인사이트, 게임 정보, 트렌드를 바탕으로 마케팅 전략과 채널별 게시물 초안을 생성합니다.

## 도구 (`tools/`)

- `tools/__init__.py` — `tools` 디렉터리를 Python 패키지로 인식시키는 초기화 파일입니다.
- `tools/common.py` — 여러 모듈이 공유하는 경로, JSON/CSV 처리 등 공통 기능을 제공합니다.
- `tools/steam_collector.py` — Steam 게임 정보와 사용자 리뷰를 수집하거나 캐시에서 불러옵니다.
- `tools/trend_collector.py` — YouTube 인기 영상과 유행 표현에서 트렌드 후보를 가져오고 정리합니다. Google 인기 검색어 수집기도 있지만 기본으로 꺼져 있습니다.
- `config/trend_sources.json` — 쓸 트렌드 수집기를 켜고 끕니다(`google_trends`: false, `youtube_popular`: true).
- `tools/reference_posts.py` — 네이버 카페·블로그(NAVER API HUB) 후기·추천 글의 제목과 본문 요약을 모아 거른 뒤 포스팅 초안 LLM에 참고 글로 넘기고, 초안이 참고 글을 그대로 옮겼는지 검사합니다.
- `tools/expression_extractor.py` — YouTube 장르 검색 영상(기본: 타워 디펜스 등, 설정으로 인기 차트로 변경 가능) 제목·댓글에서 LLM이 유행 표현 후보를 제안하면, 근거 영상에 글자 그대로 있는지와 등장 영상 수를 Python으로 검증해 트렌드 후보(`expression_candidate`)로 만듭니다.
- `tools/review_analyzer.py` — 리뷰의 VOC 범주와 감성을 분류하고 분석에 필요한 리뷰 데이터를 가공합니다.
- `tools/keyword_ranker.py` — 트렌드 후보의 관련성 및 점수를 계산해 우선순위를 정합니다.
- `tools/llm.py` — 설정된 LLM 제공자(OpenAI, Ollama, Bedrock 등)에 요청을 전달하는 공통 인터페이스입니다.
- `tools/discord_sender.py` — 시장·고객·트렌드·홍보 초안을 채널별 임베드 카드로 만들어 Discord 웹훅으로 전송합니다.
- `tools/language_insights.py` — 언어별 시장 분석 결과(market_<lang>)를 비교해 언어별 강점·불만과 다른 언어와의 차이를 계산합니다.
- `tools/demo.py` — 외부 API 호출 없이 준비된 데모 데이터를 사용해 파이프라인을 실행합니다.
- `tools/schemas.py` — Agent 간 공통 JSON 규격(Pydantic)과 검증·JSON Schema 내보내기 CLI입니다.
- `tools/s3_storage.py` — 분석 결과를 로컬 또는 S3의 `<namespace>/latest.json`, `history/`에 저장·조회합니다.

## 프롬프트 (`prompts/`)

- `prompts/market_prompt.txt` — 시장 분석 에이전트가 따를 분석 지침과 출력 형식을 정의합니다.
- `prompts/marketing_prompt.txt` — 마케팅 에이전트가 따를 전략 수립·콘텐츠 생성 지침과 출력 형식을 정의합니다.

## 설정 (`config/`)

- `config/competitors.json` — 분석할 경쟁 게임의 이름, Steam 식별자 및 기본 정보를 지정합니다.
- `config/game_info.json` — 마케팅 대상 게임의 설명, 확인된 기능, 링크와 CTA 정보를 저장합니다.
- `config/voc_categories.json` — 팀 공통 VOC 범주 코드와 한국어 설명입니다.
- `config/keyword_scoring.json` — 트렌드 키워드 점수 가중치, 임계값, 상위 개수, 트렌드 유효 시간입니다.
- `config/marketing_draft.json` — 홍보 초안 작성 단계에서만 쓸 LLM 모델(provider별)과, 초안에 우선 쓸 유행 표현(`preferred_expressions`)입니다. 트렌드 평가 등 나머지 단계는 기본 모델을 씁니다.
- `config/review_sampling.json` — VOC 표본에서 뺄 짧은 리뷰 기준(`min_text_chars`)과 게임별 비추천 최소 건수(`min_negative_per_game`)입니다.
- `config/region_languages.json` — `--region` 국가 코드를 Steam 리뷰 언어 코드로 매핑합니다(예: KR → koreana). 마케팅 단계가 이 언어의 경쟁작 리뷰 분석을 지역 참고 자료로 넘깁니다.
- `config/trend_expressions.json` — 유행 표현 추출 설정: 사용 여부, 원자료(`video_source`: genre_search/popular), 장르 검색어(`search_queries`)·검색어당 영상 수·최근 며칠·제목 필터(`title_pattern`)·채널당 최대 영상 수, 인기 차트용 YouTube 카테고리(`category_id`, 20=게임, 24=엔터테인먼트, 비우면 전체), 영상 수, 영상당 댓글 수, LLM에 넘길 댓글 길이, 최소 등장 영상 수, 최소 글자 수, 최대 후보 수, 이 단계 전용 LLM 모델(`llm_models`), 제외할 공식 영상(제목 패턴·카테고리)과 비속어 패턴입니다.
- `config/reference_posts.json` — 네이버 참고 글(포스팅 초안용) 설정: 사용 여부, 검색어, 카페·블로그 종류, 검색어당 개수, 정렬(sim/date), 합계 상한, 본문 요약 길이, 복사 판정 글자 수(`min_copy_chars`), 제외 패턴입니다.

## 공통 규격 (`schemas/`, `examples/`)

- `schemas/*.schema.json` — `python -m tools.schemas export`로 생성한 JSON Schema (common_insight, customer, market, trends, references, marketing).
- `examples/customer_insight.example.json` — 팀원 Customer Agent 결과 형식의 Mock(demo: true). 데모 실행 시 사용됩니다.
- `examples/market_insight.example.json` — Market Agent 데모 결과 예시입니다.

## 일반 실행 데이터 (`data/`)

### 원본 데이터 (`data/raw/`)

- `data/raw/steam_games.json` — 수집된 경쟁 게임의 Steam 기본 정보를 보관합니다.
- `data/raw/steam_reviews.json` — 수집된 Steam 사용자 리뷰 원본을 보관합니다.
- `data/raw/trends.json` — 검색어·인기 영상 등 트렌드 수집 결과를 보관합니다.

### 가공 데이터 (`data/processed/`)

- `data/processed/reviews.csv` — 중복 제거 등 기본 정제를 거친 리뷰 테이블입니다.
- `data/processed/classified_reviews.csv` — VOC 범주와 감성 분류 결과를 포함한 리뷰 테이블입니다.

## 일반 실행 결과 (`outputs/`)

- `outputs/market_insight.json` — 게임별 통계, VOC 분석, 근거와 시장 기회를 담은 시장 분석 결과입니다.
- `outputs/marketing_report.json` — 트렌드 평가 점수, 근거 및 추천 마케팅 전략을 담은 보고서입니다.
- `outputs/sns_posts.json` — Instagram, X, Steam 등 채널별 게시물 초안입니다.
- `outputs/shared/` — local 저장소 백엔드의 공유 결과(customer, market, trends, references, marketing). Git에서 제외됩니다.

## 데모 데이터와 결과

### 데모 입력 (`data/demo/`)

- `data/demo/raw/steam_games.json` — 데모 파이프라인에서 사용하는 예시 Steam 게임 정보입니다.
- `data/demo/raw/steam_reviews.json` — 데모 분석에 쓰이는 예시 리뷰 원본입니다.
- `data/demo/raw/trends.json` — 데모 마케팅 분석용 예시 트렌드 데이터입니다.
- `data/demo/processed/reviews.csv` — 데모 리뷰의 기본 정제 결과입니다.
- `data/demo/processed/classified_reviews.csv` — 데모 리뷰의 VOC·감성 분류 결과입니다.

### 데모 결과 (`outputs/demo/`)

- `outputs/demo/market_insight.json` — 데모 입력으로 생성한 시장 분석 결과입니다.
- `outputs/demo/marketing_report.json` — 데모 입력으로 생성한 마케팅 전략 보고서입니다.
- `outputs/demo/sns_posts.json` — 데모 입력으로 생성한 채널별 게시물 초안입니다.
- `outputs/demo/shared/` — 데모 전용 저장소. 실제 결과와 분리됩니다.

## 테스트 (`tests/`)

- `tests/test_pipeline.py` — 파이프라인의 주요 처리 흐름과 결과 형식을 확인하는 단위 테스트입니다.
- `tests/test_schemas_storage.py` — 공통 스키마, 키워드 가중치, 로컬/S3 저장소(가짜 클라이언트·Stubber) 테스트입니다.
- `tests/test_marketing_integration.py` — 인사이트 인용 규칙과 스텁 기반 live 경로 통합 테스트입니다.
