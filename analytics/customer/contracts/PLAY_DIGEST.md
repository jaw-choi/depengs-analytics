# play_digest: 개발 에이전트 하루 요약

**매일 09:05(KST)** 고객 에이전트 Lambda가 최근 24시간 플레이를 집계해 ① 공유 버킷에 JSON으로 남기고 ② 개발팀 디스코드 웹훅으로 직접 보냅니다(개발 에이전트).
웹훅 URL은 Secrets Manager `depengs/dev/discord-webhook`에만 있습니다. 다른 에이전트는 아래 JSON을 읽어 쓸 수 있습니다.

## 위치
- 버킷: `depengs-gamepulse-analysis-021151941081` (기존과 같음, 기존 `customer/` 권한 그대로)
- 최신: `customer/play_digest/latest.json`
- 이력: `customer/play_digest/history/<KST 날짜>/<HHMMSS>.json`
- 판이 2개 미만인 날은 **파일을 만들지 않습니다** → latest가 그대로면 보내지 않으면 됩니다.

## 다른 에이전트가 직접 보내려면 (선택)
1. 하루 한 번(예: 09:15) `latest.json`을 읽는다.
2. `generated_at`이 지난번에 보낸 값과 다르면 →
   `POST <기존 웹훅 URL>` 본문 `{"content": <discord.content>}` 전송 (2,000자 이하로 맞춰 둠)
3. 보낸 `generated_at`을 기록한다(중복 전송 방지).

S3 이벤트 알림을 쓰신다면 `customer/play_digest/latest.json` PutObject에 걸어도 됩니다.

## 주의
- `audience: "dev"`, `marketing_eligible: false` — **홍보 문구·마케팅 판단에 쓰지 마세요.** 개발팀 공유용입니다.
- 마케팅용 결과는 지금처럼 `customer/latest.json`(customer_insight)입니다. 둘은 별개입니다.
- 원본 행·PC ID는 들어 있지 않고 집계 수치만 있습니다.

## JSON 형태 (schema_version 1.0)
```json
{
  "schema_version": "1.0",
  "kind": "play_digest",
  "audience": "dev",
  "marketing_eligible": false,
  "generated_at": "2026-12-11T00:05:12+00:00",
  "window": {"start_utc": "...", "end_utc": "...", "start_kst": "12/10 09:05", "end_kst": "12/11 09:05"},
  "metrics": {
    "runs": {"runs": 23, "pcs": 6, "defeats": 15, "clears": 0, "quits": 8, "unfinished": 0,
             "defeat_median_wave": 12, "avg_play_min": 5.8, "quick_quits": 6, "quick_restarts": 5},
    "defeat_top_waves": [{"wave": 12, "runs": 5}, {"wave": 10, "runs": 3}],
    "merge":  {"trials": 210, "hits": 112, "expected": 119.8, "z": -1.15, "verdict": "기대 범위 안"},
    "casino": {"trials": 48, "hits": 23, "expected": 19.8, "z": 1.1, "verdict": "기대 범위 안", "net_gold": -25700},
    "health": {"crashes": 0, "crash_sessions": 0, "perf_samples": 40, "fps_avg": 59.8, "fps_1low_p10": 31.0, "cpu_avg": 12.2}
  },
  "previous": {"generated_at": "...", "runs": 18},
  "discord": {"content": "**[Depengs 개발팀 플레이 요약]** 12/10 09:05 ~ 12/11 09:05 KST\n판 23 · PC 6 · ..."}
}
```
- `z`: 표본이 10회 미만이면 `null`, `verdict`는 "표본 적음". |z| < 2 이면 "기대 범위 안", 아니면 "기대와 차이 큼, 확인 필요".
- 성능(`perf_samples` 0)이 없으면 메시지에서 성능 줄이 빠집니다.

## 메시지 예시
```
**[Depengs 개발팀 플레이 요약]** 12/10 09:05 ~ 12/11 09:05 KST
판 23 · PC 6 · 패배 15 · 클리어 0 · 그만두기 8 (지난 요약 대비 +5판)
패배 스테이지 중앙값 12 · 많이 진 곳: 12스테이지(5), 10스테이지(3)
평균 플레이 5.8분
1분 안에 그만둔 판 6 중 5판은 5분 안에 다시 시작(재시작, 이탈 아님)
합성 성공 112/210 (기대 119.8, z=-1.15, 기대 범위 안)
카지노 승 23/48 (기대 19.8, z=+1.10, 기대 범위 안) · 순손익 -25,700골드
성능: 평균 59.8fps · 1% Low 하위10% 31.0fps · 게임 CPU 12.2%
크래시 0건
_사내 개발용 수치입니다. 홍보 문구로 쓰지 마세요._
```
