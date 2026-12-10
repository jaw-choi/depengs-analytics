"""AWS 없이 가짜 DynamoDB/Firehose로 Lambda 동작을 확인하는 테스트. 실행: python3 test_lambda_function.py"""
import json, sys, types, unittest

class ClientError(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}

class FakeTable:
    def __init__(self): self.items = {}; self.fail = None
    def put_item(self, Item, ConditionExpression=None):
        if self.fail: raise ClientError(self.fail)
        if Item["event_key"] in self.items: raise ClientError("ConditionalCheckFailedException")
        self.items[Item["event_key"]] = Item

class FakeFirehose:
    def __init__(self): self.records = []
    def put_record(self, DeliveryStreamName, Record): self.records.append(json.loads(Record["Data"]))

table, fh = FakeTable(), FakeFirehose()
boto3 = types.ModuleType("boto3")
boto3.resource = lambda name: types.SimpleNamespace(Table=lambda n: table)
boto3.client = lambda name: fh
botocore = types.ModuleType("botocore"); exc = types.ModuleType("botocore.exceptions"); exc.ClientError = ClientError
sys.modules.update({"boto3": boto3, "botocore": botocore, "botocore.exceptions": exc})
import lambda_function as lf

def body(**over):
    d = {"game_id": "penguin_defense", "event_name": "run_start", "event_id": "e1",
         "installation_id": "i1", "session_id": "s1", "app_version": "1.0.0",
         "timestamp": "2026-12-07T02:13:34.399Z", "value": 2}
    d.update(over); return {"body": json.dumps(d)}

def call(ev): r = lf.lambda_handler(ev, None); return r["statusCode"], json.loads(r["body"])

class T(unittest.TestCase):
    def setUp(self): table.items.clear(); table.fail = None; fh.records.clear()
    def test_old_client_ok(self):
        self.assertEqual(call(body())[0], 200)
        item = fh.records[0]; self.assertNotIn("run_id", item); self.assertNotIn("props", item)
    def test_new_fields_saved(self):
        code, _ = call(body(event_id="e2", event_name="wave_end", run_id="r1", props={"wave": 12, "alive": 30}))
        self.assertEqual(code, 200)
        self.assertEqual(fh.records[0]["run_id"], "r1")
        self.assertEqual(json.loads(fh.records[0]["props"]), {"wave": 12, "alive": 30})
    def test_session_info_allowed(self):
        code, _ = call(body(event_id="e5", event_name="session_info", value=0, props={"lang": 0, "width": 1920, "height": 1080}))
        self.assertEqual(code, 200)
    def test_crash_allowed(self):
        code, _ = call(body(event_id="e6", event_name="crash", value=0, run_id="r9", props={"code": "0xC0000005", "offset": "0x1A2B"}))
        self.assertEqual(code, 200)
    def test_steam_events_allowed(self):
        for i, (name, props) in enumerate([("achievement", {"name": "ACH_FIRST_BOSS"}),
                                           ("leaderboard_upload", {"board": "hard", "success": True, "rank_new": 3})]):
            code, _ = call(body(event_id=f"s{i}", event_name=name, run_id="r1", props=props))
            self.assertEqual(code, 200, name)
    def test_duplicate_once(self):
        call(body(event_id="e3")); code, b = call(body(event_id="e3"))
        self.assertEqual((code, b.get("duplicate")), (200, True))
        self.assertEqual(len(table.items), 1); self.assertEqual(len(fh.records), 1)
    def test_rejects(self):
        for ev in [body(event_name="hack"), body(game_id="x"), body(props=[1]), body(props="s"),
                   body(props={"k": "x" * 3000}), body(event_id="x" * 65), body(run_id=""),
                   body(timestamp="2026-12-07T02:13:34"), {"body": "not json"}]:
            self.assertEqual(call(ev)[0], 400, ev["body"][:60])
        d = json.loads(body()["body"]); del d["installation_id"]
        self.assertEqual(call({"body": json.dumps(d)})[0], 400)
        self.assertEqual(fh.records, [])
    def test_storage_error_500_and_no_firehose(self):
        table.fail = "ProvisionedThroughputExceededException"
        self.assertEqual(call(body(event_id="e4"))[0], 500); self.assertEqual(fh.records, [])

unittest.main(verbosity=2)
