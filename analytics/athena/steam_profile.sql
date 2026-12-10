-- 스팀 프로필(동의 기반) 분석. 원칙: 결과는 항상 "플레이어 5명 이상" 묶음만 낸다(HAVING ... >= 5).
-- 개발·테스트 데이터 제외 조건은 events_live 쪽에 둔다: app_version NOT LIKE '%-dev' AND app_version <> 'test'

-- 0) 테이블 정의 -------------------------------------------------------------------------
CREATE EXTERNAL TABLE IF NOT EXISTS game_analytics.steam_profile (
  player_hash      string,
  installation_id  string,
  app_version      string,
  consent_version  int,
  collected_at     bigint,
  owned_status     string,   -- ok / private
  wishlist_status  string,   -- ok / unavailable
  owned            array<struct<appid:int, name:string, playtime_min:int, playtime_2w_min:int>>,
  wishlist         array<struct<appid:int, date_added:bigint>>
)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://game-analytics-export-137604529564/steam_profile/';

-- 게임별 장르(enrich_genres.py가 만든 파일)
CREATE EXTERNAL TABLE IF NOT EXISTS game_analytics.app_genres (
  appid   int,
  name    string,
  genres  array<string>
)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://game-analytics-export-137604529564/steam_meta/app_genres/';

-- 1) 참여 현황: 동의 수, 그중 게임 정보 공개 비율 ---------------------------------------------
SELECT count(*)                                                    AS consented_players,
       avg(CASE WHEN owned_status = 'ok' THEN 1.0 ELSE 0 END)       AS public_owned_rate,
       avg(CASE WHEN wishlist_status = 'ok' THEN 1.0 ELSE 0 END)    AS public_wishlist_rate
FROM game_analytics.steam_profile;

-- 공통: 플레이어별 우리 게임 지표(판 요약 기준)
-- (아래 쿼리들에서 WITH ours AS (...) 로 재사용)
-- ours: installation_id, runs, avg_wave, max_wave, hard_share, tutorial_skip

-- 2) 비슷한 장르(전략) 경험 구간별 우리 게임 지표 -----------------------------------------------
WITH genre_hours AS (
  SELECT p.player_hash, p.installation_id,
         sum(CASE WHEN contains(g.genres, 'Strategy') THEN o.playtime_min ELSE 0 END) / 60.0 AS strategy_hours
  FROM game_analytics.steam_profile p
  CROSS JOIN UNNEST(p.owned) AS t(o)
  LEFT JOIN game_analytics.app_genres g ON g.appid = o.appid
  WHERE p.owned_status = 'ok'
  GROUP BY 1, 2
),
ours AS (
  SELECT installation_id,
         count(*)                                                              AS runs,
         avg(CAST(json_extract_scalar(props, '$.wave') AS double))             AS avg_wave,
         avg(CASE WHEN json_extract_scalar(props, '$.mode_name') = 'hard' THEN 1.0 ELSE 0 END) AS hard_share
  FROM game_analytics.events_live
  WHERE event_name = 'run_summary' AND app_version NOT LIKE '%-dev' AND app_version <> 'test'
  GROUP BY 1
)
SELECT CASE WHEN h.strategy_hours = 0 THEN '0시간'
            WHEN h.strategy_hours < 50 THEN '50시간 미만'
            WHEN h.strategy_hours < 200 THEN '50~200시간'
            ELSE '200시간 이상' END                    AS strategy_experience,
       count(DISTINCT h.player_hash)                   AS players,
       avg(o.runs)                                     AS avg_runs,
       avg(o.avg_wave)                                 AS avg_wave,
       avg(o.hard_share)                               AS hard_share
FROM genre_hours h JOIN ours o ON o.installation_id = h.installation_id
GROUP BY 1
HAVING count(DISTINCT h.player_hash) >= 5
ORDER BY 1;

-- 3) 전체 게임 경험(총 플레이 시간) 구간별 튜토리얼 건너뛰기 비율 -----------------------------------
WITH total AS (
  SELECT p.player_hash, p.installation_id,
         reduce(p.owned, 0, (s, o) -> s + o.playtime_min, s -> s) / 60.0 AS total_hours
  FROM game_analytics.steam_profile p WHERE p.owned_status = 'ok'
),
tut AS (
  SELECT installation_id,
         max(CASE WHEN event_name = 'tutorial_skip' THEN 1 ELSE 0 END)     AS skipped,
         max(CASE WHEN event_name = 'tutorial_complete' THEN 1 ELSE 0 END) AS completed
  FROM game_analytics.events_live
  WHERE event_name IN ('tutorial_skip', 'tutorial_complete') AND app_version NOT LIKE '%-dev' AND app_version <> 'test'
  GROUP BY 1
)
SELECT CASE WHEN t.total_hours < 100 THEN '100시간 미만'
            WHEN t.total_hours < 1000 THEN '100~1000시간'
            ELSE '1000시간 이상' END          AS gaming_experience,
       count(DISTINCT t.player_hash)          AS players,
       avg(u.skipped)                         AS tutorial_skip_rate,
       avg(u.completed)                       AS tutorial_complete_rate
FROM total t JOIN tut u ON u.installation_id = t.installation_id
GROUP BY 1
HAVING count(DISTINCT t.player_hash) >= 5
ORDER BY 1;

-- 4) 우리 플레이어의 위시리스트에 많이 있는 게임(5명 이상) -------------------------------------------
SELECT w.appid, g.name, count(DISTINCT p.player_hash) AS players
FROM game_analytics.steam_profile p
CROSS JOIN UNNEST(p.wishlist) AS t(w)
LEFT JOIN game_analytics.app_genres g ON g.appid = w.appid
WHERE p.wishlist_status = 'ok'
GROUP BY 1, 2
HAVING count(DISTINCT p.player_hash) >= 5
ORDER BY players DESC
LIMIT 30;

-- 5) 우리 플레이어가 많이 플레이한 다른 게임(5명 이상, 중앙값 시간) -----------------------------------
SELECT o.appid, max(o.name) AS name,
       count(DISTINCT p.player_hash)                                    AS players,
       approx_percentile(o.playtime_min / 60.0, 0.5)                    AS median_hours
FROM game_analytics.steam_profile p
CROSS JOIN UNNEST(p.owned) AS t(o)
WHERE p.owned_status = 'ok' AND o.playtime_min >= 60
GROUP BY 1
HAVING count(DISTINCT p.player_hash) >= 5
ORDER BY players DESC
LIMIT 30;
