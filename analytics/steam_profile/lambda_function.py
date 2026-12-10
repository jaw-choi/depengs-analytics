"""steam-profile-link: 동의한 플레이어의 스팀 공개 프로필 정보를 가져와 가명으로 저장한다.

흐름
  1) 게임이 보낸 스팀 웹 API 티켓을 스팀에 검증(ISteamUserAuth/AuthenticateUserTicket) → 검증된 SteamID
     (티켓 검증 없이 SteamID만 받으면 남의 ID로 남의 정보를 가져올 수 있으므로 반드시 검증한다)
  2) SteamID → HMAC-SHA256(비밀 소금) = player_hash. 원본 SteamID는 저장·로그 어디에도 남기지 않는다.
  3) action=link   : 보유 게임·플레이 시간(공개일 때만), 공개 위시리스트를 가져와
                     s3://<버킷>/steam_profile/player=<hash>/profile.json 에 최신 값으로 덮어쓴다.
     action=unlink : 해당 player 폴더를 삭제한다(동의 철회).
  보관 기간: S3 수명 주기 규칙으로 마지막 수집 후 180일(약 6개월) 지나면 자동 삭제.

환경 변수
  SECRET_ID      Secrets Manager 비밀 이름. 값(JSON): {"publisher_key": "...", "appid": 123456, "hash_salt": "긴 임의 문자열"}
  BUCKET         저장 버킷(기본 game-analytics-export-137604529564)
  TICKET_IDENTITY 게임과 같은 값(기본 ggd-analytics)
"""
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import boto3

BUCKET = os.environ.get("BUCKET", "game-analytics-export-137604529564")
SECRET_ID = os.environ.get("SECRET_ID", "ggd/steam-profile")
TICKET_IDENTITY = os.environ.get("TICKET_IDENTITY", "ggd-analytics")
PREFIX = "steam_profile/"
PARTNER = "https://partner.steam-api.com"
PUBLIC = "https://api.steampowered.com"
MAX_TICKET_HEX = 4096
MAX_GAMES = 3000

s3 = boto3.client("s3")
secrets = boto3.client("secretsmanager")
_secret_cache = {}


def _secret():
    if not _secret_cache:
        value = json.loads(secrets.get_secret_value(SecretId=SECRET_ID)["SecretString"])
        for k in ("publisher_key", "appid", "hash_salt"):
            if not value.get(k):
                raise RuntimeError("secret missing " + k)
        _secret_cache.update(value)
    return _secret_cache


def _get_json(url, params, timeout=5):
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def _resp(code, body):
    return {"statusCode": code, "body": json.dumps(body)}


def verify_ticket(ticket_hex, sec):
    """검증된 SteamID(문자열)를 돌려준다. 실패하면 None."""
    data = _get_json(PARTNER + "/ISteamUserAuth/AuthenticateUserTicket/v1/",
                     {"key": sec["publisher_key"], "appid": sec["appid"],
                      "ticket": ticket_hex, "identity": TICKET_IDENTITY})
    params = (data.get("response") or {}).get("params") or {}
    if params.get("result") == "OK" and params.get("steamid"):
        return str(params["steamid"])
    return None


def player_hash(steamid, salt):
    return hmac.new(salt.encode("utf-8"), steamid.encode("utf-8"), hashlib.sha256).hexdigest()


def fetch_owned(steamid, sec):
    """(상태, 목록). 프로필의 게임 정보가 비공개면 Steam이 빈 응답을 준다 → 'private'."""
    data = _get_json(PARTNER + "/IPlayerService/GetOwnedGames/v1/",
                     {"key": sec["publisher_key"], "steamid": steamid,
                      "include_appinfo": 1, "include_played_free_games": 1})
    resp = data.get("response") or {}
    if "games" not in resp:
        return "private", []
    games = []
    for g in resp["games"][:MAX_GAMES]:
        games.append({"appid": int(g.get("appid", 0)),
                      "name": str(g.get("name", ""))[:200],
                      "playtime_min": int(g.get("playtime_forever", 0)),
                      "playtime_2w_min": int(g.get("playtime_2weeks", 0))})
    return "ok", games


def fetch_wishlist(steamid, sec):
    """공개 위시리스트. 비공개이거나 API가 응답하지 않으면 ('unavailable', [])."""
    try:
        data = _get_json(PUBLIC + "/IWishlistService/GetWishlist/v1/",
                         {"key": sec["publisher_key"], "steamid": steamid})
    except (urllib.error.URLError, ValueError, TimeoutError):
        return "unavailable", []
    items = (data.get("response") or {}).get("items")
    if items is None:
        return "unavailable", []
    return "ok", [{"appid": int(i.get("appid", 0)), "date_added": int(i.get("date_added", 0))} for i in items[:MAX_GAMES]]


def _delete_player(h):
    keys = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=f"{PREFIX}player={h}/"):
        keys += [{"Key": o["Key"]} for o in page.get("Contents", [])]
    for i in range(0, len(keys), 1000):
        s3.delete_objects(Bucket=BUCKET, Delete={"Objects": keys[i:i + 1000]})
    return len(keys)


def lambda_handler(event, context):
    try:
        data = json.loads(event.get("body") or "{}")
        action = data.get("action")
        ticket = data.get("ticket")
        install = data.get("installation_id")
        if action not in ("link", "unlink"):
            raise ValueError("action")
        if not isinstance(ticket, str) or not ticket or len(ticket) > MAX_TICKET_HEX or any(c not in "0123456789abcdefABCDEF" for c in ticket):
            raise ValueError("ticket")
        if not isinstance(install, str) or not install or len(install) > 64:
            raise ValueError("installation_id")
        consent_version = int(data.get("consent_version", 0))
        app_version = str(data.get("app_version", ""))[:32]
    except (ValueError, TypeError):
        return _resp(400, {"success": False, "error": "Invalid request"})

    try:
        sec = _secret()
        steamid = verify_ticket(ticket, sec)
        if not steamid:
            return _resp(403, {"success": False, "error": "Ticket not valid"})
        h = player_hash(steamid, sec["hash_salt"])

        if action == "unlink":
            deleted = _delete_player(h)
            print(json.dumps({"event": "unlink", "player_hash": h[:12], "deleted": deleted}))
            return _resp(200, {"success": True, "deleted": deleted})

        owned_status, owned = fetch_owned(steamid, sec)
        wish_status, wishlist = fetch_wishlist(steamid, sec)
        record = {
            "player_hash": h,
            "installation_id": install,
            "app_version": app_version,
            "consent_version": consent_version,
            "collected_at": int(time.time()),
            "owned_status": owned_status,
            "wishlist_status": wish_status,
            "owned": owned,
            "wishlist": wishlist,
        }
        s3.put_object(Bucket=BUCKET, Key=f"{PREFIX}player={h}/profile.json",
                      Body=json.dumps(record, ensure_ascii=False).encode("utf-8"),
                      ContentType="application/json", ServerSideEncryption="AES256")
        print(json.dumps({"event": "link", "player_hash": h[:12], "owned": owned_status,
                          "games": len(owned), "wishlist": wish_status}))
        return _resp(200, {"success": True, "owned_status": owned_status, "wishlist_status": wish_status})
    except (urllib.error.URLError, TimeoutError, RuntimeError) as e:
        # 원본 SteamID나 티켓은 로그에 남기지 않는다(오류 종류만)
        print(json.dumps({"event": "error", "type": type(e).__name__}))
        return _resp(502, {"success": False, "error": "Upstream error"})
