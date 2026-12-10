"""프로젝트 경로, 파일 입출력, 시간 및 HTTP 요청 공통 기능을 제공합니다."""
import json
import time
import urllib.request
import urllib.parse
import urllib.error
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]

def now():
    return datetime.now(timezone.utc).isoformat()

def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))

def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)

def http(url, params=None, payload=None, headers=None, retries=2, timeout=30):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    # 한글을 \uXXXX로 바꾸면 본문이 약 1.6배 커져 Discord가 413을 낸 적이 있어 UTF-8 그대로 보낸다
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={
        "User-Agent": "GamePulseResearch/1.0",
        **({"Content-Type": "application/json; charset=utf-8"} if data else {}),
        **(headers or {})
    })
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == retries:
                raise RuntimeError(f"HTTP {exc.code} at {urllib.parse.urlsplit(url).hostname}") from None
            try:
                delay = min(30, float(exc.headers.get("Retry-After", 2 ** attempt)))
            except ValueError:
                delay = 2 ** attempt
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries:
                raise RuntimeError(f"Network error at {urllib.parse.urlsplit(url).hostname}") from None
            delay = 2 ** attempt
        time.sleep(max(0, delay))

def get_json(url, params=None):
    return json.loads(http(url, params=params))
