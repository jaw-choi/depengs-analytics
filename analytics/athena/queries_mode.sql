-- 모드 관련 분석 쿼리 (events_live 기준). 테스트·개발 데이터 제외: app_version NOT IN ('test') AND app_version NOT LIKE '%-dev'

-- 1) 처음 고른 모드: 이 PC에서 첫 판(run_number = 1)의 모드 분포
SELECT json_extract_scalar(props, '$.mode_name') AS first_mode,
       count(DISTINCT installation_id)         AS players
FROM game_analytics.events_live
WHERE event_name = 'run_start'
  AND CAST(json_extract_scalar(props, '$.run_number') AS integer) = 1
  AND app_version <> 'test' AND app_version NOT LIKE '%-dev'
GROUP BY 1
ORDER BY players DESC;

-- 2) 모드별 성적 요약(노말·하드·무한)
SELECT json_extract_scalar(props, '$.mode_name')                               AS mode,
       count(*)                                                                AS runs,
       count(DISTINCT installation_id)                                         AS players,
       avg(CAST(json_extract_scalar(props, '$.wave') AS double))               AS avg_wave,
       approx_percentile(CAST(json_extract_scalar(props, '$.wave') AS double), 0.5) AS median_wave,
       avg(CAST(json_extract_scalar(props, '$.score') AS double))              AS avg_score,
       max(CAST(json_extract_scalar(props, '$.score') AS bigint))              AS max_score,
       avg(CASE WHEN json_extract_scalar(props, '$.result') = 'clear' THEN 1.0 ELSE 0 END) AS clear_rate,
       avg(CASE WHEN json_extract_scalar(props, '$.new_record') = 'true' THEN 1.0 ELSE 0 END) AS new_record_rate,
       avg(CAST(json_extract_scalar(props, '$.play_sec') AS double))           AS avg_play_sec
FROM game_analytics.events_live
WHERE event_name = 'run_summary'
  AND app_version <> 'test' AND app_version NOT LIKE '%-dev'
GROUP BY 1;

-- 3) 무한 모드 플레이어별 최고 기록(리더보드)
SELECT installation_id,
       max(CAST(json_extract_scalar(props, '$.score') AS bigint))  AS best_score,
       max(CAST(json_extract_scalar(props, '$.wave') AS integer))  AS best_wave,
       count(*)                                                     AS endless_runs
FROM game_analytics.events_live
WHERE event_name = 'run_summary'
  AND json_extract_scalar(props, '$.mode_name') = 'endless'
  AND app_version <> 'test' AND app_version NOT LIKE '%-dev'
GROUP BY 1
ORDER BY best_score DESC
LIMIT 50;
