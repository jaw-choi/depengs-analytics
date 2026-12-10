"""Agent 간 분석 결과를 로컬 파일 또는 S3에 저장·조회하는 모듈입니다.

레이아웃(로컬과 S3 동일):
    <prefix>/<namespace>/latest.json                         가장 최근 '성공' 결과
    <prefix>/<namespace>/history/YYYY-MM-DD/<run_id>.json   모든 실행 이력

- namespace: customer, market, trends, marketing, market_<language> (언어 지정 Market 실행)
- 가상(demo) 데이터는 별도 루트(로컬 outputs/demo/shared, S3 demo/ 접두사)에 저장해 실제 결과와 섞지 않는다.
- 버킷 이름·백엔드는 환경변수로 관리한다. 인증은 boto3 기본 자격 증명 체인(프로필/역할)을 사용하며
  코드나 설정 파일에 키를 쓰지 않는다. 이 모듈은 버킷을 생성하거나 정책을 변경하지 않는다.

환경변수:
    STORAGE_BACKEND   local(기본) | s3
    GAMEPULSE_S3_BUCKET   공통 분석 버킷 이름 (s3일 때 필수)
    GAMEPULSE_S3_PREFIX   버킷 내 공통 접두사 (선택, 기본 없음)
    AWS_REGION            S3 클라이언트 리전
"""
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .schemas import validate

NAMESPACES = ("customer", "market", "trends", "marketing")
SCHEMA_KIND = {"customer": "customer", "market": "market", "trends": "trends", "references": "references",
               "marketing": "marketing"}
DEMO_PREFIX = "demo"
# A market run limited to one Steam review language is stored as market_<language>
# (e.g. market_koreana), so it never replaces market/latest.json, which the Marketing Agent reads.
_MARKET_LANGUAGE = re.compile(r"^market_[a-z]{2,20}$")


def schema_kind(namespace):
    if namespace in SCHEMA_KIND:
        return SCHEMA_KIND[namespace]
    if isinstance(namespace, str) and _MARKET_LANGUAGE.match(namespace):
        return "market"
    raise StorageError(f"Unknown namespace: {namespace}")


def market_namespace(language="all"):
    return "market" if language in (None, "", "all") else f"market_{language}"
_RUN_ID = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")


class StorageError(RuntimeError):
    pass


def new_run_id():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]


class ResultStore:
    """namespace별 latest/history를 관리한다. backend는 local 또는 s3."""

    def __init__(self, backend="local", *, demo=False, root=None, bucket=None, prefix="", client=None):
        if backend not in ("local", "s3"):
            raise StorageError("STORAGE_BACKEND must be local or s3")
        self.backend, self.demo = backend, demo
        parts = [p for p in (prefix or "").strip("/").split("/") if p]
        if demo:
            parts.append(DEMO_PREFIX)
        self.prefix = "/".join(parts)
        if backend == "local":
            if root is None:
                raise StorageError("local storage requires root directory")
            self.root = Path(root)
        else:
            if not bucket:
                raise StorageError("Set GAMEPULSE_S3_BUCKET for S3 storage")
            self.bucket = bucket
            if client is None:
                import boto3
                client = boto3.client("s3", region_name=os.getenv("AWS_REGION") or None)
            self.client = client

    @classmethod
    def from_env(cls, project_root, demo=False, backend=None, client=None):
        backend = backend or os.getenv("STORAGE_BACKEND", "local")
        local_root = Path(project_root) / ("outputs/demo/shared" if demo else "outputs/shared")
        # demo 로컬 루트는 경로 자체가 분리되어 있으므로 demo 접두사를 추가하지 않는다.
        if backend == "local":
            store = cls("local", demo=demo, root=local_root)
            store.prefix = ""
            return store
        return cls("s3", demo=demo, bucket=os.getenv("GAMEPULSE_S3_BUCKET"),
                   prefix=os.getenv("GAMEPULSE_S3_PREFIX", ""), client=client)

    # ---------- 내부 I/O ----------
    def _key(self, *parts):
        return "/".join(p for p in (self.prefix, *parts) if p)

    def location(self, key):
        return f"s3://{self.bucket}/{key}" if self.backend == "s3" else str(self.root / key)

    def _put(self, key, document):
        body = json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8")
        if self.backend == "s3":
            self.client.put_object(Bucket=self.bucket, Key=key, Body=body,
                                   ContentType="application/json; charset=utf-8")
        else:
            path = self.root / key
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".json.tmp")
            temp.write_bytes(body)
            temp.replace(path)

    def _get(self, key):
        if self.backend == "s3":
            try:
                body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
            except Exception as exc:  # botocore ClientError(NoSuchKey/404/403 등)
                code = getattr(exc, "response", {}).get("Error", {}).get("Code")
                if code in ("NoSuchKey", "404"):
                    return None
                raise StorageError(f"S3 get failed for {key}: {code or type(exc).__name__}") from None
        else:
            path = self.root / key
            if not path.exists():
                return None
            body = path.read_bytes()
        return json.loads(body.decode("utf-8"))

    # ---------- 공개 API ----------
    def save(self, namespace, document, run_id=None):
        """검증 후 history에 저장하고, status가 success이면 latest.json을 갱신한다."""
        kind = schema_kind(namespace)
        if bool(document.get("demo")) != self.demo:
            raise StorageError("Refusing to mix demo and real data in the same storage location")
        run_id = run_id or document.get("run_id") or new_run_id()
        if not _RUN_ID.match(run_id):
            raise StorageError("run_id may contain only letters, digits, '.', '_' and '-'")
        document = {**document, "run_id": run_id}
        validate(kind, document)
        date = str(document.get("generated_at", ""))[:10] or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        history_key = self._key(namespace, "history", date, f"{run_id}.json")
        self._put(history_key, document)
        result = {"run_id": run_id, "history": self.location(history_key), "latest": None}
        if document.get("status") == "success":
            latest_key = self._key(namespace, "latest.json")
            self._put(latest_key, document)
            result["latest"] = self.location(latest_key)
        return result

    def load_latest(self, namespace, required=False):
        """latest.json을 읽어 규격 검증 후 반환한다. 없으면 None(required면 오류)."""
        kind = schema_kind(namespace)
        key = self._key(namespace, "latest.json")
        document = self._get(key)
        if document is None:
            if required:
                raise StorageError(f"No {namespace} result at {self.location(key)}")
            return None
        if bool(document.get("demo")) != self.demo:
            raise StorageError(f"{self.location(key)} demo flag does not match the requested mode")
        validate(kind, document)
        return document

    def load_run(self, namespace, run_id, generated_at):
        """history에서 특정 run을 읽는다(generated_at의 날짜 폴더). 없으면 None."""
        kind = schema_kind(namespace)
        if not run_id or not _RUN_ID.match(str(run_id)):
            raise StorageError(f"Invalid {namespace} run_id: {run_id!r}")
        key = self._key(namespace, "history", str(generated_at or "")[:10], f"{run_id}.json")
        document = self._get(key)
        if document is None:
            return None
        if bool(document.get("demo")) != self.demo or document.get("run_id") != run_id:
            raise StorageError(f"{self.location(key)} does not match the requested run")
        validate(kind, document)
        return document

    def latest_location(self, namespace):
        return self.location(self._key(namespace, "latest.json"))
