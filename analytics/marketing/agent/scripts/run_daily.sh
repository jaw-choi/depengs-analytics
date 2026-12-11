#!/usr/bin/env bash
# 매일 정기 실행용: 전체 분석(시장·트렌드·홍보 초안) 후 Discord 전송.
# crontab 예시 (서버 시간대가 UTC일 때 KST 10:00 = UTC 01:00):
#   0 1 * * * /home/ec2-user/depengs-analytics/analytics/marketing/agent/scripts/run_daily.sh
# 이전 실행이 끝나지 않았으면 이번 실행은 건너뛴다(flock). 로그는 logs/daily_YYYY-MM-DD.log, 30일 보관.
set -euo pipefail

AGENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="$AGENT_DIR/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/daily_$(TZ=Asia/Seoul date +%F).log"

exec >>"$LOG_FILE" 2>&1
exec 9>"$LOG_DIR/.run_daily.lock"
if ! flock -n 9; then
    echo "[$(TZ=Asia/Seoul date '+%F %T %Z')] previous run still in progress; skipped"
    exit 0
fi

echo "[$(TZ=Asia/Seoul date '+%F %T %Z')] start"
cd "$AGENT_DIR"
# cron은 PATH가 짧고 .env를 자동으로 읽지 않으므로 venv의 python을 직접 쓴다(.env는 main.py가 읽음).
status=0
"$AGENT_DIR/.venv/bin/python" main.py --send-discord || status=$?
echo "[$(TZ=Asia/Seoul date '+%F %T %Z')] end (exit $status)"

find "$LOG_DIR" -name 'daily_*.log' -mtime +30 -delete
exit "$status"
