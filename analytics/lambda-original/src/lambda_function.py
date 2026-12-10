import json
import boto3
import time
from datetime import datetime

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
    "unit_upgrade", "unit_sell", "tutorial_complete", "tutorial_skip"
}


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

        item = {
            "game_id": data["game_id"],
            "event_key": (
                str(int(timestamp.timestamp() * 1000))
                + "#" + data["event_id"]
            ),
            "event_name": data["event_name"],
            "event_id": data["event_id"],
            "installation_id": data["installation_id"],
            "session_id": data["session_id"],
            "app_version": data["app_version"],
            "value": int(data.get("value", 0)),
            "received_at": int(time.time()),
            "expires_at": int(time.time()) + 86400 * 90
        }

        table.put_item(Item=item)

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
