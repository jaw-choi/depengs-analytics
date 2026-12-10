"""AWS·스팀 없이 가짜 응답으로 steam-profile-link 동작을 확인하는 테스트. 실행: python3 test_lambda_function.py"""
import io, json, sys, types, unittest, urllib.error, urllib.parse
from contextlib import redirect_stdout

STEAMID = "76561198000000001"

class FakeS3:
    def __init__(self): self.objects = {}
    def put_object(self, Bucket, Key, Body, **kw): self.objects[Key] = Body
    def get_paginator(self, name):
        s3 = self
        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k} for k in s3.objects if k.startswith(Prefix)]}
        return P()
    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]: self.objects.pop(o["Key"], None)

class FakeSecrets:
    def get_secret_value(self, SecretId):
        return {"SecretString": json.dumps({"publisher_key": "PUBKEY", "appid": 999, "hash_salt": "salt-123"})}

s3, sm = FakeS3(), FakeSecrets()
boto3 = types.ModuleType("boto3")
boto3.client = lambda name: s3 if name == "s3" else sm
sys.modules["boto3"] = boto3
import lambda_function as lf

class Steam:
    """URL 경로별 가짜 응답. mode로 상황을 바꾼다."""
    def __init__(self): self.mode = {}; self.calls = []
    def urlopen(self, req, timeout=5):
        url = req.full_url; self.calls.append(url)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        if "AuthenticateUserTicket" in url:
            if self.mode.get("down"): raise urllib.error.URLError("down")
            ok = q.get("ticket") == "abcd" and q.get("identity") == "ggd-analytics" and q.get("key") == "PUBKEY"
            body = {"response": {"params": {"result": "OK", "steamid": STEAMID}}} if ok else {"response": {"error": {"errorcode": 101}}}
        elif "GetOwnedGames" in url:
            body = {"response": {}} if self.mode.get("private") else {"response": {"game_count": 2, "games": [
                {"appid": 10, "name": "Tower Game", "playtime_forever": 600, "playtime_2weeks": 30},
                {"appid": 20, "name": "Roguelike", "playtime_forever": 1200}]}}
        elif "GetWishlist" in url:
            if self.mode.get("nowish"): raise urllib.error.URLError("no")
            body = {"response": {"items": [{"appid": 30, "priority": 1, "date_added": 1700000000}]}}
        else:
            raise AssertionError(url)
        return io.BytesIO(json.dumps(body).encode())

steam = Steam()
lf.urllib.request.urlopen = steam.urlopen

def call(**body):
    base = {"action": "link", "ticket": "abcd", "installation_id": "inst-1", "app_version": "1.1.4", "consent_version": 1}
    base.update(body)
    out = io.StringIO()
    with redirect_stdout(out):
        r = lf.lambda_handler({"body": json.dumps(base)}, None)
    return r["statusCode"], json.loads(r["body"]), out.getvalue()

class T(unittest.TestCase):
    def setUp(self): s3.objects.clear(); steam.mode = {}; steam.calls.clear()

    def test_link_saves_without_raw_steamid(self):
        code, body, logs = call()
        self.assertEqual((code, body["owned_status"], body["wishlist_status"]), (200, "ok", "ok"))
        (key, raw), = s3.objects.items()
        rec = json.loads(raw)
        self.assertEqual(rec["player_hash"], lf.player_hash(STEAMID, "salt-123"))
        self.assertIn(rec["player_hash"], key)
        self.assertEqual([g["playtime_min"] for g in rec["owned"]], [600, 1200])
        self.assertEqual(rec["wishlist"][0]["appid"], 30)
        self.assertNotIn(STEAMID, raw.decode()); self.assertNotIn(STEAMID, key); self.assertNotIn(STEAMID, logs)
        self.assertNotIn("abcd", logs)

    def test_private_profile_and_no_wishlist(self):
        steam.mode = {"private": True, "nowish": True}
        code, body, _ = call()
        self.assertEqual((code, body["owned_status"], body["wishlist_status"]), (200, "private", "unavailable"))

    def test_forged_ticket_rejected_and_nothing_fetched(self):
        code, _, _ = call(ticket="ffff")
        self.assertEqual(code, 403)
        self.assertEqual(s3.objects, {})
        self.assertFalse(any("GetOwnedGames" in c for c in steam.calls))

    def test_unlink_deletes(self):
        call(); self.assertEqual(len(s3.objects), 1)
        code, body, _ = call(action="unlink")
        self.assertEqual((code, body["deleted"], s3.objects), (200, 1, {}))

    def test_bad_requests(self):
        for kw in [dict(action="steal"), dict(ticket="zz"), dict(ticket=""), dict(ticket="a" * 5000),
                   dict(installation_id=""), dict(installation_id="x" * 65), dict(consent_version="x")]:
            self.assertEqual(call(**kw)[0], 400, kw)

    def test_steam_down_502_without_leak(self):
        steam.mode = {"down": True}
        code, _, logs = call()
        self.assertEqual(code, 502); self.assertNotIn(STEAMID, logs); self.assertNotIn("abcd", logs)

unittest.main(verbosity=2)
