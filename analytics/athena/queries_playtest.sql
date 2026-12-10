-- 플레이테스트 분석 쿼리 (events_live 기준)
-- 상황: 현장 PC 1대를 여러 참가자가 돌아가며 사용, 게임을 껐다 켜지 않을 수도 있음
--   → installation_id(PC 1대) 하나에 여러 사람의 판이 섞임.
--   → "판" 기준 분석은 run_id로 정확. "사람" 기준은 판 사이 쉬는 시간으로 추정(추정치임을 명시).
-- 새 참가자로 보는 조건(둘 중 하나):
--   1) 앞 판이 끝나고 다음 판 시작까지 gap_sec 초 이상 비었을 때 (기본 60초, 4번 쿼리로 근거 확인 후 조정)
--   2) 게임을 새로 켰을 때(session_id가 바뀜)
-- 기간: 아래 '2026-12-10' 날짜를 플테 날짜로 맞추고, 필요하면 시각 범위도 추가
-- 개발·테스트 데이터 제외: app_version <> 'test' AND app_version NOT LIKE '%-dev'

-- 0) 판 + 추정 참가자 뷰 (한 번 실행해 두면 아래 쿼리에서 재사용)
CREATE OR REPLACE VIEW game_analytics.playtest_runs AS
WITH starts AS (
  SELECT run_id, installation_id, session_id, app_version,
         event_time_kst                                   AS start_kst,
         json_extract_scalar(props, '$.mode_name')        AS mode
  FROM game_analytics.events_live
  WHERE event_name = 'run_start' AND run_id IS NOT NULL
    AND event_date_kst = DATE '2026-12-10'
    AND app_version <> 'test' AND app_version NOT LIKE '%-dev'
),
ends AS (
  SELECT run_id,
         max(event_time_kst)                                            AS end_kst,
         max(json_extract_scalar(props, '$.result'))                    AS result,
         max(CAST(json_extract_scalar(props, '$.wave') AS integer))     AS wave,
         max(CAST(json_extract_scalar(props, '$.play_sec') AS double))  AS play_sec,
         max(CAST(json_extract_scalar(props, '$.score') AS bigint))     AS score
  FROM game_analytics.events_live
  WHERE event_name = 'run_summary' AND run_id IS NOT NULL
  GROUP BY run_id
),
runs AS (
  SELECT s.*, e.end_kst, e.result, e.wave, e.play_sec, e.score,
         lag(coalesce(e.end_kst, s.start_kst)) OVER w AS prev_end_kst,   -- 앞 판 끝(끝 기록이 없으면 시작 시각)
         lag(s.session_id) OVER w                     AS prev_session
  FROM starts s LEFT JOIN ends e ON s.run_id = e.run_id
  WINDOW w AS (PARTITION BY s.installation_id ORDER BY s.start_kst)
),
flagged AS (
  SELECT *,
         date_diff('second', prev_end_kst, start_kst) AS gap_sec,
         CASE WHEN prev_end_kst IS NULL                                 THEN 1   -- 이 PC 첫 판
              WHEN session_id <> prev_session                           THEN 1   -- 게임 재시작
              WHEN date_diff('second', prev_end_kst, start_kst) >= 60   THEN 1   -- 60초 이상 쉼
              ELSE 0 END AS new_player
  FROM runs
)
SELECT *,
       installation_id || '-' || CAST(sum(new_player) OVER (PARTITION BY installation_id ORDER BY start_kst
                                      ROWS UNBOUNDED PRECEDING) AS varchar) AS player_key
FROM flagged;

-- 1) 요약: 총 판 수, 추정 참가자 수, 1인당 평균 판 수, 다시 도전한 비율(2판 이상 한 참가자 비율)
SELECT sum(n)                                         AS runs,
       count(*)                                       AS est_players,
       CAST(sum(n) AS double) / count(*)              AS runs_per_player,
       avg(CASE WHEN n >= 2 THEN 1.0 ELSE 0 END)      AS retry_rate
FROM (SELECT player_key, count(*) AS n FROM game_analytics.playtest_runs GROUP BY player_key);

-- 2) 참가자의 "첫 판"(처음 해 본 경험): 모드, 도달 스테이지, 결과
SELECT mode,
       count(*)                                         AS first_runs,
       avg(wave)                                        AS avg_wave,
       approx_percentile(wave, 0.5)                     AS median_wave,
       avg(CASE WHEN result = 'clear' THEN 1.0 ELSE 0 END) AS clear_rate,
       avg(play_sec)                                    AS avg_play_sec
FROM (
  SELECT *, row_number() OVER (PARTITION BY player_key ORDER BY start_kst) AS nth
  FROM game_analytics.playtest_runs
)
WHERE nth = 1
GROUP BY mode;

-- 3) 판 기준(정확): 어느 스테이지에서 끝났는지 분포 → 난이도 벽 찾기
SELECT mode, wave, count(*) AS runs_ended_here
FROM game_analytics.playtest_runs
WHERE end_kst IS NOT NULL
GROUP BY mode, wave
ORDER BY mode, wave;

-- 4) 기준값 근거: 판 사이 쉬는 시간 분포. 사람 교대는 보통 긴 쪽 덩어리로 보임 → 60초가 맞는지 확인
SELECT CASE WHEN gap_sec < 10  THEN 'a) 10초 미만'
            WHEN gap_sec < 30  THEN 'b) 10~30초'
            WHEN gap_sec < 60  THEN 'c) 30~60초'
            WHEN gap_sec < 120 THEN 'd) 1~2분'
            WHEN gap_sec < 300 THEN 'e) 2~5분'
            ELSE                    'f) 5분 이상' END AS gap_bucket,
       count(*) AS run_pairs
FROM game_analytics.playtest_runs
WHERE gap_sec IS NOT NULL AND session_id = prev_session
GROUP BY 1
ORDER BY 1;

-- 5) 민감도: 기준값을 30초/60초/120초/300초로 바꾸면 추정 참가자 수가 얼마나 달라지는지
SELECT t.threshold_sec,
       sum(CASE WHEN prev_end_kst IS NULL OR session_id <> prev_session OR gap_sec >= t.threshold_sec
                THEN 1 ELSE 0 END) AS est_players
FROM game_analytics.playtest_runs
CROSS JOIN (VALUES 30, 60, 120, 300) AS t(threshold_sec)
GROUP BY t.threshold_sec
ORDER BY t.threshold_sec;
