-- 분석용 뷰: Firehose → S3 실시간 경로(events_stream) 기반
-- - event_id 기준 중복 제거 (재전송 대비)
-- - 한국 시간: UTC + 9시간 (한국은 서머타임 없음)
--   참고: AT TIME ZONE 결과를 timestamp로 CAST하면 Athena에서 UTC로 돌아가므로 사용하지 않음
-- - dt: Firehose CustomTimeZone=Asia/Seoul 이므로 "S3에 도착한 한국 날짜" 폴더. WHERE dt 범위 지정 시 스캔량 절감
-- - run_id, props: 2026-12-07 Lambda v2부터 저장 (이전 데이터는 NULL). props는 JSON 문자열 → json_extract_scalar(props, '$.키')
-- 이력: 2026-12-07 생성(검증: 원본 5,514건 = 뷰 5,514건, UTC 02:13 → KST 11:13), 같은 날 run_id·props 추가
-- 선행 DDL: ALTER TABLE game_analytics.events_stream ADD COLUMNS (run_id string, props string);
CREATE OR REPLACE VIEW game_analytics.events_live AS
SELECT game_id, event_name, event_id, installation_id, session_id, app_version, value, run_id, props, dt,
       event_time_utc,
       event_time_utc + INTERVAL '9' HOUR       AS event_time_kst,
       date(event_time_utc + INTERVAL '9' HOUR) AS event_date_kst
FROM (
  SELECT *,
         from_unixtime(CAST(split_part(event_key, '#', 1) AS bigint) / 1E3) AS event_time_utc,
         row_number() OVER (PARTITION BY event_id ORDER BY received_at) AS rn
  FROM game_analytics.events_stream
)
WHERE rn = 1;
