# Depengs GamePulse — 런북 & 트러블슈팅

실행 순서, 실험 기록, 자주 나는 오류와 해결 방법을 정리한 문서입니다.
설계 배경은 [DESIGN.md](DESIGN.md), 파일별 역할은 [FILE_GUIDE.md](FILE_GUIDE.md), Customer Agent 연동 규격은 [CUSTOMER_CONTRACT.md](CUSTOMER_CONTRACT.md)를 참고하세요.

---

## 1. 실행 전 점검

| 항목 | 확인할 것 |
|---|---|
| `.env` | `LLM_PROVIDER`, `LLM_MODEL`, `OPENAI_API_KEY`, `YOUTUBE_API_KEY`, `STORAGE_BACKEND`, `GAMEPULSE_S3_BUCKET` (+ 필요 시 `GAMEPULSE_S3_PREFIX`, `AWS_REGION`, `DISCORD_WEBHOOK_URL`) |
| `config/game_info.json` | `placeholder: false`, `game_name`과 `verified_features`가 실제 확인된 사실인지 |
| `config/competitors.json` | 경쟁작 App ID 목록 (기본: Rogue Tower, Kingdom Rush 5, Bloons TD 6) |
| 저장소 | `STORAGE_BACKEND=s3`이면 **demo 실행도 S3의 `demo/` 경로에 저장**됩니다. 로컬에만 남기려면 `--storage local` |
| 테스트 | `python -m pytest -q` (네트워크·LLM 호출 없음) |

> 비밀값(API 키, 토큰)은 `.env`에만 넣고, 코드·채팅·Git에 올리지 않습니다.

---

## 2. 실행 런북

### 2.1 연결 확인 (오프라인)
```bash
python -m pytest -q
python main.py --demo --storage local      # 외부 호출 없이 전체 흐름 확인
```

### 2.2 실제 실행 순서 (권장)
```bash
# ① 소량으로 market 연결 테스트
python main.py --stage market --limit 20 --sample 5

# ② 전체 market 분석 (전체 언어)
python main.py --stage market --limit 200 --sample 50

# ③ 지역(KR) 참고용 한국어 리뷰 분석 — marketing이 market_koreana/를 참고 자료로 씀
python main.py --stage market --language koreana --limit 200 --sample 50

# ④ marketing 단계 (트렌드 실시간 수집 + 유행 표현 추출 + 홍보 초안)
python main.py --stage marketing --region KR

# ⑤ 결과 확인 후 필요하면 Discord 전송
python main.py --stage marketing --region KR --send-discord
```
- 한 번에 돌리려면: `python main.py --limit 200 --sample 50 --region KR`
- 5개 언어를 각각 분석하려면: `python main.py --stage market --language all-split`
- 수집을 다시 하지 않고 LLM 단계만 다시 돌리려면: `--cache` (Steam은 `data/raw/`, 트렌드는 저장소 `trends/latest.json` 사용)

### 2.3 결과 위치
| 결과 | 로컬 | 저장소 (local: `outputs/shared/`, S3: `s3://<버킷>/<prefix>/`) |
|---|---|---|
| 시장 분석 | `outputs/market_insight*.json` | `market/`, `market_<언어>/` |
| 트렌드 후보 | `data/raw/trends.json` | `trends/` |
| 네이버 참고 글 | `data/raw/reference_posts.json` | `references/` |
| 마케팅 초안 | `outputs/marketing_report.json`, `outputs/sns_posts.json` | `marketing/` |
| 리뷰·VOC 라벨 | `data/processed/reviews*.csv`, `classified_reviews*.csv` | — |

각 저장소 폴더는 `latest.json`(마지막 성공 결과)과 `history/YYYY-MM-DD/<run_id>.json`(모든 실행)을 가집니다.

### 2.4 비용·할당량 (1회 실행 기준, 대략)
| 항목 | 사용량 |
|---|---|
| YouTube Data API | 게임 인기 영상 1 + 장르 검색 100×검색어 수(기본 3개 = 300) + 영상 정보 최대 3 + 댓글 0(기본, 제목만) ≈ **304 units** (일일 한도 10,000) |
| 유행 표현 추출 LLM (gpt-4.1) | 입력 약 5만 자, **1회 약 $0.05~0.1** |
| 나머지 LLM (gpt-4o-mini) | VOC 분류(8건씩 묶음), 시장 해석 1회, 트렌드 평가 1회, 홍보 초안 1회 |

---

## 3. 실험 기록 (2026-12-09)

### 3.1 market 결과 활용 범위 확장
| 실험 | 결과 / 결정 |
|---|---|
| market 결과 중 marketing이 실제로 쓰는 필드 확인 | `insights`와 `summary`만 사용, **`metrics.positioning`은 만들어 놓고 안 쓰고 있었음** |
| positioning 전달 | 적용. `market_positioning`으로 게임명을 붙여 LLM에 전달. 참고용, ref 인용 불가 |
| 지역 언어 분석 전달 | 적용. `config/region_languages.json`으로 `--region` → Steam 언어 매핑(KR → koreana). `market/latest.json`의 해당 언어 행 + `market_koreana/latest.json` 요약을 `regional_market`으로 전달. 참고용, ref 인용 불가 |

> Steam 언어 코드는 ISO가 아니라 Steam 고유 이름입니다: `koreana`, `schinese`, `tchinese`, `japanese`, `english`.

### 3.2 트렌드(인기 검색어 / 유행어) 소스 실험

**기존 수집기 실측 (KR)**
| 소스 | 결과 | 판단 |
|---|---|---|
| Google 인기 급상승 검색어 RSS | "압수수색", "주가순자산비율", "월미도" 등 뉴스·주식·스포츠 | 게임 홍보와 무관, 대부분 평가 단계에서 탈락 예상 |
| YouTube 게임 카테고리 인기 영상 제목 | e스포츠·메이플·리니지 영상 제목 통째 | 제목 전체가 후보 1개라 유행 표현이 분리되지 않음 |

**검토 후 채택하지 않은 방법**
| 방법 | 채택하지 않은 이유 |
|---|---|
| LLM이 자기 지식으로 유행어 + 근거 추천 | 학습 시점 이후 유행을 모르고, 근거·출처를 지어낼 수 있어 검증 불가 |
| X(트위터) API | 2026년 기준 사용량 과금(트렌드 조회 요청당 약 $0.01, 게시물 읽기 1건당 약 $0.005) + 개발자 계정·결제 필요 → 보류 |
| 틱톡·인스타그램 해시태그 | 공식 API 없음, 웹 페이지 수집은 약관·안정성 문제 |
| 네이버 | 실시간 검색어 서비스 종료(2021), 데이터랩은 지정한 단어의 검색량만 제공 |

**채택: YouTube 제목·댓글에서 유행 표현 추출** (`tools/expression_extractor.py`)
1. 장르 검색어(`search_queries`: 타워 디펜스·디펜스 게임·랜덤 디펜스)로 최근 30일 영상을 조회수 순으로 찾아 최대 150개의 **제목**을 수집 (`comments_per_video`를 올리면 상위 댓글도 함께, 작성자 정보는 받지 않음). `video_source: "popular"`로 바꾸면 예전처럼 인기 차트 영상을 쓴다
2. LLM이 유행 표현과 근거 영상 ID를 제안
3. Python 검증: 근거 영상 제목·댓글에 글자 그대로 있는지, 전체 영상 중 몇 개에 나오는지 다시 세기, 비속어·최소 글자 수 검사
4. 통과한 표현은 `expression_candidate` 후보로 기존 안전성·관련성 평가와 점수 계산을 거침

### 3.3 유행 표현 추출 튜닝 기록
| # | 설정 | 결과 | 다음 조치 |
|---|---|---|---|
| 1 | 전체 카테고리, 댓글 10, gpt-4o-mini, 최소 2개 영상 | 진짜, 역시, 개추, 너무 좋아요 — **평범한 단어 위주** | 카테고리 변경 |
| 2 | 엔터(24), 나머지 동일 | 진짜, 귀여워, 개웃기네, 텐션, 부럽다 — 소폭 개선 | 모델 변경 |
| 3 | 엔터, **gpt-4.1** + 공식 영상(MV·티저 등) 제외 | 도파민, 개귀엽네, 삑사리, 텐션 — 평범한 단어 사라짐, 지어낸 근거 0건 | 댓글 증가, 비속어 제외 |
| 4 | 엔터, **댓글 20**, "개-" 등 비속어 제외 | 레전드, 도파민, 텐션, 짬 — "짬"은 "짬뽕" 부분 일치 의심 | 최소 2글자 규칙 추가 |
| 5 | 엔터, **최소 1개 영상** | 17개 통과: 동공 지진, 이불킥, 킹받게하는, 찐텐 등. **"존잘·존예" 통과** | "존-" 비속어 추가 차단 |
| 6 | **게임(20)**, 최소 1개 영상 | 7개 통과: ㄷㄷ, 현기증, 감다살, 고봉밥, 고트, 찐텐, 쭈굴 | 게임 카테고리로 확정 |
| 7 | 게임(20), 2026-12-10 실행 | 방제, 인방 그 자체, 조리돌림, 회피기동 — **차트가 스트리머 방송 위주라 방송가 은어만 나옴**, 홍보에 쓸 만한 건 꿀잼·레전드·고트뿐 | **장르 검색으로 출처 변경** |

**확정 설정** (`config/trend_expressions.json`)
| 키 | 값 | 이유 |
|---|---|---|
| `video_source` | `"genre_search"` | 인기 차트는 방송 콘텐츠 위주라 우리 게임을 살 사람들의 말이 아님 (`"popular"`로 되돌릴 수 있음) |
| `search_queries` | 타워 디펜스, 디펜스 게임, 랜덤 디펜스 | 장르로만 한정("스팀 디펜스 게임"은 할인·추천 영상이 섞여 제외). 검색어 1개당 할당량 100 units |
| `videos_per_query` / `published_within_days` | 50 / 30 | 검색어당 영상 수(최대 50, 할당량은 개수와 무관하게 100), 최근 며칠 안의 영상만 (조회수 순). 아래 필터 후 `video_limit`(150)개까지 사용 |
| `comments_per_video` | 0 (제목만) | 제목은 유튜버가 쓴 훅 문구라 홍보 문장에 바로 쓸 말이 많고, 댓글은 잡담·비속어·방송인 이야기가 섞임. 댓글을 끄면 댓글 할당량도 0 |
| `title_pattern` | `"[가-힣]"` | 제목에 한글이 있는 영상만. 지역·언어 지정만으로는 "타워 디펜스" 검색 결과가 영어 Roblox 영상으로 채워짐 |
| `max_per_channel` | 2 | 한 채널의 연재 영상(예: 같은 게임 시리즈 5편)이 자료를 독차지하지 않게 |
| `category_id` | `"20"` (게임) | `video_source: "popular"`일 때만 사용 |
| `min_videos` | 1 | 2일 때 "킹받네", "동공 지진" 같은 실제 유행어가 탈락 |
| `min_expression_chars` | 2 | 한 글자는 다른 단어 속 부분 일치가 많음 |
| `llm_models.openai` | `gpt-4.1` | gpt-4o-mini는 "평범한 단어 제외" 지시를 지키지 못함 |
| `exclude_category_ids` / `exclude_title_patterns` | 음악(10), MV·Teaser·티저·예고편 등 | 공식 홍보 영상은 유행 표현 원자료로 부적합 |
| `exclude_expression_patterns` | "개-", "존-" 접두어, 주요 욕설·초성 | 비속어는 홍보 문구에 쓸 수 없음 |

**네이버 참고 글 (포스팅 초안용, 2026-12-10)** — `config/reference_posts.json`, `tools/reference_posts.py`

네이버 카페·블로그 글은 유행 표현 추출에 쓰지 않고, 포스팅 초안 LLM에 `reference_posts`(제목 + 본문 요약)로만 넘긴다. 사람들이 디펜스 게임을 후기·추천할 때 무엇을 강조하고 어떤 구성·말투로 쓰는지 참고하는 용도이며, 문장 복사·다른 게임 이름·참고 글 내용을 우리 게임 사실처럼 쓰는 것은 프롬프트로 막는다. 초안이 참고 글과 공백 제외 `min_copy_chars`(15)자 이상 같으면 다시 쓰게 하고, 남으면 경고한다(검증된 기능 문장과 겹치는 부분은 제외).

| 키 | 값 | 이유 |
|---|---|---|
| `search_queries` | 디펜스 게임 후기, 타워디펜스 후기, 웨이브 디펜스 후기, 디펜스 게임 추천 | 직접 플레이한 사람의 후기·추천 글. "게임 소개"는 장르가 섞이고 소개문 말투라 제외 |
| `sort` | `"sim"` (정확도순) | 최신순은 스트리머 방송 후기·다른 장르 글이 많이 섞임 |
| `per_query` / `limit` | 30 / 150 | 검색어·종류별로 번갈아 담아 카페·블로그 합쳐 150개. 한 검색어가 독차지하지 않게 |
| `snippet_chars` | 160 | 본문 요약(해시태그 제거) 길이. API는 전체 본문을 주지 않는다 |
| `exclude_patterns` | '쳐', 쿠폰, 광고·협찬, 방송 후기, 거래 글 + 유행 표현용 비속어 패턴 | 참고 자료는 일부 빠져도 되므로 초안 검사보다 넓게 거름('쳐들어오는 적' 같은 말도 빠짐) |

API: 네이버 클라우드 플랫폼 **NAVER API HUB** 검색(`naverapihub.apigw.ntruss.com/search/v1/{blog,cafearticle}`, 헤더 `X-NCP-APIGW-API-KEY-ID`/`X-NCP-APIGW-API-KEY`). `.env`의 `NAVER_CLIENT_ID`/`NAVER_CLIENT_SECRET`에 API HUB 애플리케이션 인증 정보를 넣는다. developers.naver.com(openapi.naver.com) 키와는 호환되지 않는다(401 `024`). 하루 호출 한도 25,000회, 1회 실행에 8번 호출. 카페 글은 작성일이 오지 않는다. 결과는 저장소 `references/`(규격 `schemas/reference_report.schema.json`, 제목·요약·링크, 작성자 정보 없음)와 `data/raw/reference_posts.json`에 저장되고, `--cache` 실행 때 저장소의 `references/latest.json`을 다시 쓴다. 초안의 `inputs.references`에 사용한 run이 기록된다.

**알려진 한계**
- LLM의 **뜻풀이는 검증하지 않습니다.** 예: "감다살"(감 다 살았다)을 "감탄이 나올 정도로 살벌하다"로 잘못 설명. 게시 전 사람이 확인해야 합니다.
- 하루치 자료라서 "늘 쓰는 말"과 "새로 뜨는 말"을 구분하지 못합니다. 개선 후보: 며칠치를 쌓아서 평소보다 급증한 표현만 고르기.
- LLM 응답이 실행마다 조금씩 달라서 같은 데이터라도 결과가 바뀔 수 있습니다.

---

## 4. 트러블슈팅

### 4.1 실행 옵션 오류
| 메시지 | 원인 | 해결 |
|---|---|---|
| `Require 1 <= sample <= limit <= 1000` | `--sample`이 `--limit`보다 큼 | `--sample` ≤ `--limit`로 조정 |
| `--language other than all is a separate comparison run: use it with --stage market` | 언어 지정 실행을 marketing과 함께 돌림 | `--stage market --language koreana`로 따로 실행 |
| `Discord requires real marketing report` | `--demo` 또는 `--stage market`에 `--send-discord` | 실제 marketing 실행에서만 사용 |
| `Failed: Discord delivery: RuntimeError: HTTP 413` | 메시지 하나가 Discord에 비해 너무 큼(언어별 시장 분석이 늘어 시장분석 메시지가 커짐) | 2026-12-10 수정: 본문을 UTF-8로 보내고(약 40% 감소), 413이면 카드 묶음을 반으로 나눠 자동 재전송. 초안은 저장돼 있으니 `--stage discord`로 다시 보냄 |

### 4.2 market 단계
| 메시지 | 원인 | 해결 |
|---|---|---|
| `No reviews for app <id>` | Steam에서 리뷰를 못 받음 (App ID 오류, 일시 장애) | `config/competitors.json`의 App ID 확인, 잠시 후 재시도 |
| `Store details unavailable` | Steam 상점 정보 API 응답 없음 | 재시도. 계속 실패하면 `competitors.json` 해당 게임에 `"fallback": {"name": ..., "description": ...}`를 넣어 수동 정보 사용 |
| `No usable reviews` / `No reviews left for VOC sampling` | 정제·짧은 리뷰 제외 후 남은 리뷰 없음 | `--limit` 늘리기, `config/review_sampling.json`의 `min_text_chars` 낮추기 |
| `Cache must contain real game data` | `--cache`인데 `data/raw/`가 비었거나 demo 데이터 | `--cache` 없이 한 번 실행해 수집 |
| `Market failed for: ...` | `all-split` 중 일부 언어 실패 | 해당 언어만 `--language <언어>`로 다시 실행 |
| `limitations`에 `No japanese reviews for: ...` | 그 언어 리뷰가 없는 게임 | 정상. 해당 게임은 그 언어 분석에서 빠짐 |

### 4.3 marketing 단계
| 메시지 | 원인 | 해결 |
|---|---|---|
| `Edit config/game_info.json with verified game facts first` | `placeholder: true`이거나 `game_name` 비어 있음 | 실제 정보 입력 후 `placeholder: false` |
| `No market result at ...` | `--stage marketing` 단독인데 `market/latest.json` 없음 | market 단계 먼저 실행 |
| `No cached trends; run without --cache first` | `trends/latest.json` 없음 | `--cache` 없이 한 번 실행 |
| `Cache region differs from requested region` | 저장된 트렌드의 지역과 `--region`이 다름 | `--cache` 없이 해당 지역으로 새로 수집 |
| `Unknown insight reference: ...` | LLM이 목록에 없는 인사이트 ID를 인용 → **저장 안 됨** | 재실행. 반복되면 프롬프트·모델 점검 |
| `... cannot be used as claim` | 경쟁작·AI 인사이트를 자사 사실(claim)로 씀 → 저장 안 됨 | 재실행. 규칙대로 동작한 것 |
| `Post cites a feature not listed in game_info.verified_features` | 확인되지 않은 기능을 홍보 | 재실행, 또는 실제 기능이면 `verified_features`에 추가 |
| `Do not mix demo and real reports` / `... synthetic customer data ...` | demo 결과와 실제 결과를 섞음 | 같은 모드의 결과만 사용, Mock 고객 파일은 `--demo`에서만 |

### 4.4 경고 (실행은 계속됨)
| 경고 | 의미 / 조치 |
|---|---|
| `Customer Agent result not found at ...` | 팀원 결과 없음 → 경쟁작 가설만으로 초안 생성. 팀원 업로드 확인 |
| `No koreana review analysis for region KR; run --stage market --language koreana.` | 지역 참고 자료 없음. `--demo`에서는 정상 (가상 데이터에 한국어 없음) |
| `No review language mapped for region XX` | `config/region_languages.json`에 지역 추가 |
| `YOUTUBE_API_KEY not set; YouTube trends skipped.` | `.env`에 키 추가. 없으면 트렌드 없이 일반 장르 문구로 초안 생성 |
| `get_popular_videos failed` (Google 인기 검색어를 켠 경우 `get_trending_searches failed`도) | 해당 수집기 실패, 나머지는 계속 진행 |
| `extract_expressions failed: ...` | 유행 표현 추출 실패 (YouTube 할당량 초과, LLM 오류 등). 할당량·키·모델명 확인 |
| `Expression candidates dropped by evidence check: N` | LLM 제안 중 검증 탈락 수. 정상 동작 |
| `Expired or undated trend candidates excluded.` | 48시간 넘은 후보 제외. 새로 수집 |
| `No fresh trends available ...` | 쓸 트렌드 없음 → 일반 장르 해시태그로만 작성 |

### 4.5 외부 서비스
| 증상 | 원인 | 해결 |
|---|---|---|
| `HTTP 403 at www.googleapis.com` | YouTube 키 오류, API 미활성화, 일일 할당량 초과 | Google Cloud 콘솔에서 키·YouTube Data API v3 활성화·할당량 확인 |
| 댓글이 빈 영상 | 댓글 사용 중지 영상 (403) | 정상. 자동으로 건너뜀 |
| `HTTP 429` / `5xx` | 요청 과다·일시 장애 | 자동 재시도(최대 2회). 계속되면 잠시 후 재실행 |
| `OPENAI_API_KEY is required (or use --demo)` | 키 없음 | `.env`에 추가 |
| `Set GAMEPULSE_S3_BUCKET for S3 storage` | S3 사용인데 버킷 미설정 | `.env`에 버킷 추가 또는 `--storage local` |
| `S3 get failed for ...: AccessDenied` | IAM 권한 부족 | 버킷 정책·IAM 정책 양쪽 확인 ([CUSTOMER_CONTRACT.md](CUSTOMER_CONTRACT.md) 권한 예시) |
| `... demo flag does not match the requested mode` | demo 결과가 실제 경로(또는 반대)에 있음 | 잘못 올라간 파일 확인·정리 |

### 4.6 Windows 콘솔에서 한글이 깨질 때
Git Bash나 PowerShell에서 결과를 출력할 때 한글이 `����`로 보이면 출력 인코딩 문제입니다. 파일 내용은 정상입니다.
```bash
PYTHONIOENCODING=utf-8 python main.py ...
```
