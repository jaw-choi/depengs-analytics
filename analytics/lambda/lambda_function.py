import json
import boto3
import time
from datetime import datetime
from botocore.exceptions import ClientError

table = boto3.resource("dynamodb").Table("game-events")
firehose = boto3.client("firehose")
FIREHOSE_STREAM = "game-events-firehose"

ALLOWED_GAMES = {
    "snowball",
    "meteor_run",
    "penguin_defense"
}

ALLOWED_EVENTS = {
    "app_open", "game_start", "game_end",
    "score", "play_time", "survival_time",
    "death_reason", "stage_start", "stage_clear",
    "stage_fail", "merge_success",
    "merge_fail", "upgrade",
    # Depengs
    "run_start", "run_defeat", "run_clear", "run_quit", "run_playtime",
    "casino_enter", "casino_gold", "unit_merge", "unit_merge_success",
    "unit_upgrade", "unit_sell", "tutorial_complete", "tutorial_skip",
    # Depengs 플레이테스트(2026-12) 추가: 상세 정보는 props(JSON)에 담는다
    "wave_end", "run_summary", "item_pick", "augment_pick",
    "casino_result", "merge_result", "tutorial_step",
    "session_info", "crash",
    # Steam 연동(업적 달성, 리더보드 제출 결과)
    "achievement", "leaderboard_upload",
    # 성능 모니터링(2026-12-10): 30초마다 FPS·CPU·메모리·개체 수
    "perf_sample"
}

MAX_ID_LEN = 64          # event_id, installation_id, session_id, run_id
MAX_VERSION_LEN = 32
MAX_PROPS_BYTES = 2048   # props를 JSON 문자열로 만들었을 때 최대 크기


def _short_str(data, key, max_len, required=True):
    v = data.get(key)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v or len(v) > max_len:
        raise ValueError(f"Invalid {key}")
    return v


def lambda_handler(event, context):
    try:
        data = json.loads(event.get("body") or "{}")

        if data["game_id"] not in ALLOWED_GAMES:
            raise ValueError("Invalid game")

        if data["event_name"] not in ALLOWED_EVENTS:
            raise ValueError("Invalid event")

        timestamp = datetime.fromisoformat(
            data["timestamp"].replace("Z", "+00:00")
        )

        if timestamp.tzinfo is None:
            raise ValueError("Timezone required")

        event_id = _short_str(data, "event_id", MAX_ID_LEN)

        item = {
            "game_id": data["game_id"],
            "event_key": (
                str(int(timestamp.timestamp() * 1000))
                + "#" + event_id
            ),
            "event_name": data["event_name"],
            "event_id": event_id,
            "installation_id": _short_str(data, "installation_id", MAX_ID_LEN),
            "session_id": _short_str(data, "session_id", MAX_ID_LEN),
            "app_version": _short_str(data, "app_version", MAX_VERSION_LEN),
            "value": int(data.get("value", 0)),
            "received_at": int(time.time()),
            "expires_at": int(time.time()) + 86400 * 90
        }

        # 선택 필드: 예전 클라이언트는 보내지 않으므로 없으면 저장하지 않는다
        run_id = _short_str(data, "run_id", MAX_ID_LEN, required=False)
        if run_id is not None:
            item["run_id"] = run_id

        props = data.get("props")
        if props is not None:
            if not isinstance(props, dict):
                raise ValueError("Invalid props")
            props_json = json.dumps(props, ensure_ascii=False, separators=(",", ":"))
            if len(props_json.encode("utf-8")) > MAX_PROPS_BYTES:
                raise ValueError("props too large")
            item["props"] = props_json   # 문자열로 저장 → Athena에서 json_extract로 조회

        # 같은 이벤트 재전송이면 저장하지 않고 성공으로 응답 (S3 쪽 중복도 막힘)
        try:
            table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(event_key)"
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return {
                    "statusCode": 200,
                    "body": json.dumps({"success": True, "duplicate": True})
                }
            print("dynamodb put_item failed:", e)
            return {
                "statusCode": 500,
                "body": json.dumps({"success": False, "error": "Storage error"})
            }

        try:
            firehose.put_record(
                DeliveryStreamName=FIREHOSE_STREAM,
                Record={"Data": json.dumps(item)}
            )
        except Exception as e:
            print("firehose put_record failed:", e)

        return {
            "statusCode": 200,
            "body": json.dumps({"success": True})
        }

    except (KeyError, ValueError, TypeError):
        return {
            "statusCode": 400,
            "body": json.dumps({"success": False, "error": "Invalid request"})
        }
