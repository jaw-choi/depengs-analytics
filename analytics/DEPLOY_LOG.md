# AWS 변경 기록 (game-analytics)

## 2026-12-07 Lambda v2 배포
- 백업: `game-event-collector` 버전 1 = 배포 전 원본 (설명 `before-playtest-2026-12-07 original`, 원본 코드 사본 `lambda-original/`)
- 배포: 버전 2 = `lambda/lambda_function.py` (sha256 02bdd591…), API는 $LATEST 호출이므로 즉시 반영
  - 허용 이벤트 추가: wave_end, run_summary, item_pick, augment_pick, casino_result, merge_result, tutorial_step
  - 선택 필드 run_id(≤64자), props(JSON 객체, ≤2KB, 문자열로 저장)
  - ID 길이 검사, DynamoDB 조건부 저장(같은 event_key면 200 + duplicate, Firehose 미전송), DynamoDB 오류 시 500
- 되돌리기: 콘솔 Lambda → 버전 1 코드 사용, 또는 `lambda-original/src`를 다시 배포
- 검증(실제 API): 예전 형식 200 / 새 형식 200 / 같은 이벤트 재전송 200+duplicate(1건만 저장) / 허용 외 이벤트 400
- 테스트 이벤트는 app_version='test', installation_id='test-install' → 분석 시 제외

## 2026-12-07 Glue/Athena
- `ALTER TABLE game_analytics.events_stream ADD COLUMNS (run_id string, props string)`
- 뷰 `game_analytics.events_live` 생성·갱신 (`athena/events_live.sql`)
- Athena CLI 결과 저장 위치: `s3://game-analytics-export-137604529564/athena-results/` (primary 작업 그룹에 기본 위치가 없어 CLI에서 지정)

## 확인만 하고 바꾸지 않은 것
- API 쓰로틀 초당 20 / 순간 50 유지(사용자 결정). 429 대비는 클라이언트 재전송으로 해결 예정
- Lambda 계정 동시성 한도 10 → 예약 동시성 설정 불가, 증가 신청 안 함
- 로그 보존 14일, 예산 알림 월 $20 유지
- Firehose: CustomTimeZone=Asia/Seoul → dt는 한국 날짜

## 2026-12-07 Lambda v3 배포
- 허용 이벤트에 `session_info` 추가(언어·해상도). sha256 1245c03f…, 로컬 테스트 6개 통과, 실제 API 200 확인
- 배포는 CloudShell 두 번째 탭에서 진행(첫 탭은 사용자의 다른 프로젝트 세션이라 건드리지 않음)

## 클라이언트 데이터 추가(같은 날)
- `session_info`: 언어(lang 0 KR,1 EN,2 ZH_CN,3 ZH_TW,4 JA), 화면 너비·높이
- `run_start` props: mode_name, run_number(이 PC 누적, run_count.txt), run_in_session, best_before, endless_unlocked
- `run_summary` props 추가: mode_name, run_number, score, best_before, best_now, new_record,
  sec_x1/sec_x2/sec_x4(속도별 실제 시간), speed_end, speed_changes, clicks, hotkeys, hk_*(키별), history_open_key/click
- `wave_end` props 추가: speed
- 버전 규칙: 밸런스·규칙이 바뀌는 빌드를 배포할 때마다 BuildVersion 숫자를 올린다(설치 프로그램 버전과 같게). Debug 빌드는 자동으로 -dev
- 분석 쿼리: `athena/queries_mode.sql` (처음 고른 모드, 모드별 성적, 무한 모드 기록)

## 2026-12-07 실제 플레이 검증(새 빌드, 1.1.4-dev 3판)
- session_info(한국어, 1280x720), run_number 1→2→3, 판 시작 최고 점수 이월, 속도별 시간(실제 경과와 일치), 클릭 수 정상
- 수정: new_record 기준을 `score > best_before` → `best_now > best_before`로 변경(그만두기는 최고 기록이 저장되지 않는데 신기록으로 표시되던 문제)
- 미검증: merge_result, casino_result, augment_pick, item_pick, 단축키(hk_*), 증강 기록 창, 무한 모드(아직 해금 전)
- 추가 검증(4번째 판): run_number가 재실행 후에도 누적(3→4), 단축키 키별 집계(총 28회), 증강 기록 창 열기 1회(Z 2번=열기+닫기), 그만두기 new_record=false
- 여전히 미검증: merge_result, casino_result, augment_pick, item_pick(판이 웨이브 1에서 끝나 해당 행동 없음) → 12/9 리허설에서 확인

## 2026-12-07 위치·언어 변경 추가
- app_open props: os_locale(예 ko-KR), os_region(Windows "국가 또는 지역" ISO2, 예 KR), utc_offset_min(예 540), tz(예 Korea Standard Time) — IP는 수집하지 않음
- session_info: trigger=start(시작), 설정에서 언어 변경 시 trigger=settings로 다시 전송(SharedSettingsUI.h 1줄, LF로 저장)
- 서버(Lambda) 변경 없음: 둘 다 기존 허용 이벤트
- Steam: 플레이테스트는 설치 파일로 직접 배포 → Steam 연동 사용 안 함(feature/telemetry 브랜치에만 업적·리더보드 코드 있음)

## 2026-12-07 feature/telemetry 브랜치에서 필요한 기능만 가져옴(병합 아님, GameAnalytics에 다시 구현)
- crash: 처리되지 않은 예외 시 pending.jsonl에 crash 1줄(run_id, 예외 코드, exe 기준 위치 offset) → 다음 실행 때 전송. 잠금 없는 Win32 파일 쓰기, 이전 예외 처리기로 이어 줌
- app_open에 gpu(주 그래픽 카드 이름), screen_w/screen_h(주 모니터 해상도) 추가
- 수집 끄기: %LOCALAPPDATA%\GameAnalytics\penguin_defense\enabled.txt 에 0 → 전송 안 함
- 가져오지 않음: 별도 Telemetry 시스템·로컬 로그(중복), wave_start·tutorial_end(기존 이벤트로 대체), Steam 업적·리더보드·설치 스크립트 Steam DLL(직접 배포라 불필요)
- Lambda v4: 허용 목록에 crash 추가, sha256 100ac5bf…, 로컬 테스트 7개 통과
- 테스트 프로그램 모드 3: 판 시작 후 일부러 크래시 → 모드 2로 다시 실행하면 crash 전송

## 2026-12-07 스팀 연동 가져옴(feature/telemetry → tutorial, GameAnalytics 기준으로 다시 구성)
- 새 파일: Project/SteamIntegration.h/.cpp — SDK가 있으면 동작, 없으면 아무것도 안 함(설치 파일 빌드 영향 없음)
- 업적 10종(튜토리얼, 첫 보스, 노말 3·5·8스테이지, 클리어, 무한 첫 진입, 합성 10회, 카지노 1만, 30% 이하 성공), 판 단위 업적은 실제 판에서만(튜토리얼 연습 제외)
- 리더보드 3개: GGD_NORMAL, GGD_ENDLESS, GGD_HARD(하드 추가), FindOrCreateLeaderboard로 자동 생성, 더 높은 점수만 유지
- 분석: session_info에 platform(steam/direct), steam_country, steam_lang, steam_appid, steam_build, steam_branch. achievement·leaderboard_upload 이벤트. SteamID는 수집 안 함
- 호출 위치: main(Init·Shutdown·session_info), MainMenu·TestMap1 Update(RunCallbacks), TestMap1::EnterGameOver(OnRunEnd), WaveSystem(OnWaveReached), GameStats::RecordBossKill, FirstRunTutorial(완료), ItemManager 증강 확률 성공
- 프로젝트 파일: 구성 6개에 steamworks 헤더·라이브러리 경로, x64 Debug/Release에 steam_api64.dll 빌드 후 복사(있을 때만), 파일 목록에 SteamIntegration·AnalyticsHooks 추가. 설치 스크립트에 steam_api64.dll(없으면 건너뜀)
- Lambda v5: achievement, leaderboard_upload 허용, sha256 41fa5559…, 로컬 테스트 8개 통과
- 미검증: SDK가 있을 때의 실제 스팀 코드 경로(SDK 다운로드에 스팀웍스 로그인 필요) → SDK 넣고 빌드해서 확인

## 2026-12-07 스팀 프로필 분석(동의 기반) — 코드만 완성, 꺼져 있음(kEnabled=false), AWS 배포 안 함
- 게임: SteamProfileConsent.h/.cpp(새 파일) — 첫 실행 메인 메뉴 동의 창(TutorialPanel 재사용, Enter=동의 안 함), 동의 상태 파일 steam_profile_consent.txt, consent 이벤트, 스팀 웹 API 티켓을 /steam-link로 전송. 철회=설정 초기화
- 게임 연결: MainMenu.h/.cpp(창 생성·매 프레임·표시 중 입력 막기), main.cpp(OnStartup), SharedSettingsUI.h(초기화 시 철회), SteamIntegration(RequestWebApiTicket), GameAnalytics(InstallationId·AppVersion·DataDirectory·IsEnabled·PostOnce, 민감 요청 본문은 실패 로그에 안 남김)
- 서버: steam_profile/lambda_function.py — 티켓 검증(AuthenticateUserTicket) → HMAC 해시 → GetOwnedGames·공개 위시리스트 → S3 steam_profile/player=<hash>/profile.json, unlink 시 삭제. 원본 SteamID·티켓 저장·로그 안 함. 로컬 테스트 6개 통과
- 설정 파일: iam_policy.json(최소 권한), lifecycle.json(180일), README.md(켜는 순서), CONSENT_TEXT.md(동의 문구 초안)
- 분석: athena/steam_profile.sql(테이블 2 + 분석 5, 모두 5명 이상 묶음만), enrich_genres.py(상점 공개 정보로 장르 채우기). SQL 문법 검사 통과
- 켜기 전 필요: 발행사 Web API 키, Secrets Manager, Lambda·API 경로 배포, consent 이벤트 허용(수집 Lambda 다음 버전), kEnabled=true, 스팀 SDK 빌드 확인, 개인정보 안내 게시·검토
