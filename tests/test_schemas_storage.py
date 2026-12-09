"""공통 JSON 스키마 검증과 로컬/S3 저장소 동작을 외부 호출 없이 확인합니다."""
import copy
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.common import ROOT, load
from tools.keyword_ranker import check_weights, rank_keywords
from tools.s3_storage import ResultStore, StorageError, market_namespace
from tools.schemas import SCHEMA_FILES, SchemaError, json_schema, validate

CUSTOMER = load(ROOT / "examples/customer_insight.example.json")
MARKET = load(ROOT / "examples/market_insight.example.json")


def live(doc):
    doc = copy.deepcopy(doc)
    doc["demo"] = False
    doc.pop("run_id", None)
    return doc


class FakeS3:
    """put_object/get_object만 흉내 내는 메모리 S3 (AWS 호출 없음)."""
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[(Bucket, Key)] = Body

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}


class SchemaTests(unittest.TestCase):
    def test_examples_are_valid(self):
        validate("customer", CUSTOMER)
        validate("market", MARKET)

    def test_schema_files_are_up_to_date(self):
        for kind, name in SCHEMA_FILES.items():
            self.assertEqual(json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8")), json_schema(kind),
                             f"Run: python -m tools.schemas export ({name})")

    def test_rejects_bad_insights(self):
        cases = [
            lambda d: d["insights"][0].update(sentiment="good"),
            lambda d: d["insights"][0].update(category="UX/UI"),
            lambda d: d["insights"][0].update(evidence=[]),
            lambda d: d["insights"][0].update(extra_field=1),
            lambda d: d["insights"].append(copy.deepcopy(d["insights"][0])),          # duplicate id
            lambda d: d["insights"][2].update(marketing_eligible=True),               # AI result as claim
            lambda d: d.update(generated_at="2026-12-09T00:00:00"),                   # no timezone
            lambda d: d.pop("limitations"),
        ]
        for mutate in cases:
            doc = copy.deepcopy(CUSTOMER)
            mutate(doc)
            with self.assertRaises(SchemaError):
                validate("customer", doc)

    def test_market_insights_cannot_be_marketing_claims(self):
        doc = copy.deepcopy(MARKET)
        doc["insights"][0]["marketing_eligible"] = True
        with self.assertRaises(SchemaError):
            validate("market", doc)
        doc = copy.deepcopy(MARKET)
        doc["insights"][0]["source_type"] = "human"
        with self.assertRaises(SchemaError):
            validate("market", doc)

    def test_keyword_weights_configurable(self):
        trends = [{"keyword": "타워 디펜스", "source": "s", "popularity_raw": "100"},
                  {"keyword": "디펜스 밈", "source": "s", "popularity_raw": "50"}]
        assessments = [{"candidate_id": 0, "keyword": "타워 디펜스", "safe": True, "relevance": 80, "customer_fit": 80},
                       {"candidate_id": 1, "keyword": "디펜스", "safe": True, "relevance": 80, "customer_fit": 80}]
        default = {r["candidate_id"]: r["score"] for r in rank_keywords(trends, assessments, threshold=0)}
        self.assertEqual(default, {0: 86.0, 1: 71.0})          # 0.5*80+0.3*100+0.2*80 / 0.3*50
        relevance_only = rank_keywords(trends, assessments, threshold=0,
                                       weights={"relevance": 1, "popularity": 0, "customer_fit": 0})
        self.assertEqual({r["score"] for r in relevance_only}, {80.0})
        with self.assertRaises(ValueError):
            check_weights({"relevance": 0.9, "popularity": 0.3, "customer_fit": 0.2})


class StorageTests(unittest.TestCase):
    def test_local_latest_and_history(self):
        with TemporaryDirectory() as directory:
            store = ResultStore.from_env(directory, backend="local")
            self.assertIsNone(store.load_latest("customer"))
            saved = store.save("customer", live(CUSTOMER), run_id="run-1")
            self.assertTrue(Path(saved["history"]).exists())
            self.assertIn("2026-12-09", saved["history"])
            self.assertEqual(store.load_latest("customer")["run_id"], "run-1")
            failed = {**live(CUSTOMER), "status": "failed"}
            saved = store.save("customer", failed, run_id="run-2")
            self.assertIsNone(saved["latest"])                      # 실패는 latest를 덮지 않음
            self.assertEqual(store.load_latest("customer")["run_id"], "run-1")
            self.assertTrue(str(store.latest_location("market")).startswith(str(Path(directory) / "outputs" / "shared")))

    def test_language_market_run_has_its_own_namespace(self):
        self.assertEqual(market_namespace("all"), "market")
        self.assertEqual(market_namespace("koreana"), "market_koreana")
        with TemporaryDirectory() as directory:
            store = ResultStore.from_env(directory, demo=True, backend="local")
            store.save("market", MARKET, run_id="global")
            store.save("market_koreana", MARKET, run_id="korean")
            self.assertEqual(store.load_latest("market")["run_id"], "global")
            self.assertEqual(store.load_latest("market_koreana")["run_id"], "korean")
            for bad in ("market_", "market_../x", "trends_koreana"):
                with self.assertRaises(StorageError):
                    store.save(bad, MARKET)

    def test_demo_and_real_are_separated(self):
        with TemporaryDirectory() as directory:
            real = ResultStore.from_env(directory, backend="local")
            demo = ResultStore.from_env(directory, demo=True, backend="local")
            with self.assertRaises(StorageError):
                real.save("customer", CUSTOMER)                     # demo 문서를 실제 저장소에
            with self.assertRaises(StorageError):
                demo.save("customer", live(CUSTOMER))
            demo.save("customer", CUSTOMER)
            self.assertIsNone(real.load_latest("customer"))
            with self.assertRaises(StorageError):
                real.load_latest("customer", required=True)

    def test_invalid_documents_are_not_stored(self):
        with TemporaryDirectory() as directory:
            store = ResultStore.from_env(directory, backend="local")
            bad = live(CUSTOMER)
            bad["insights"][0]["category"] = "Fun"
            with self.assertRaises(SchemaError):
                store.save("customer", bad)
            with self.assertRaises(StorageError):
                store.save("customer", live(CUSTOMER), run_id="../escape")
            self.assertFalse((Path(directory) / "outputs/shared/customer").exists())

    def test_s3_layout_with_fake_client(self):
        client = FakeS3()
        store = ResultStore("s3", bucket="analysis-bucket", prefix="team1/", client=client)
        self.assertIsNone(store.load_latest("market"))
        saved = store.save("market", live(MARKET), run_id="r1")
        self.assertEqual(saved["latest"], "s3://analysis-bucket/team1/market/latest.json")
        self.assertIn(("analysis-bucket", "team1/market/history/2026-12-09/r1.json"), client.objects)
        self.assertEqual(store.load_latest("market")["run_id"], "r1")
        demo = ResultStore("s3", demo=True, bucket="analysis-bucket", prefix="team1", client=client)
        demo.save("customer", CUSTOMER)
        self.assertIn(("analysis-bucket", "team1/demo/customer/latest.json"), client.objects)

    def test_s3_requires_bucket_env(self):
        with self.assertRaises(StorageError):
            ResultStore("s3", bucket=None, client=FakeS3())

    def test_boto3_request_shape_with_stubber(self):
        import boto3
        from botocore.stub import Stubber, ANY
        client = boto3.client("s3", region_name="ap-northeast-2",
                              aws_access_key_id="testing", aws_secret_access_key="testing")
        store = ResultStore("s3", bucket="analysis-bucket", client=client)
        with Stubber(client) as stub:
            for key in ("market/history/2026-12-09/r1.json", "market/latest.json"):
                stub.add_response("put_object", {}, {"Bucket": "analysis-bucket", "Key": key, "Body": ANY,
                                                     "ContentType": "application/json; charset=utf-8"})
            stub.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404,
                                  expected_params={"Bucket": "analysis-bucket", "Key": "customer/latest.json"})
            stub.add_client_error("get_object", service_error_code="AccessDenied", http_status_code=403,
                                  expected_params={"Bucket": "analysis-bucket", "Key": "trends/latest.json"})
            store.save("market", live(MARKET), run_id="r1")
            self.assertIsNone(store.load_latest("customer"))
            with self.assertRaises(StorageError):
                store.load_latest("trends")
            stub.assert_no_pending_responses()


if __name__ == "__main__":
    unittest.main()
