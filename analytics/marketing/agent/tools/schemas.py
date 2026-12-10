"""Agent 간 공유하는 공통 JSON 규격(Pydantic)과 검증·스키마 내보내기 기능입니다.

Pydantic 모델이 단일 기준(source of truth)이며, schemas/*.schema.json 파일은
`python -m tools.schemas export`로 생성합니다. 다른 저장소의 팀원은 JSON Schema 파일만으로
jsonschema 등을 이용해 같은 규격을 검증할 수 있습니다.

검증 명령:  python -m tools.schemas validate customer path/to/customer.json
"""
import json
import sys
from pathlib import Path
from typing import Any, Literal, Optional, Union

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

SCHEMA_VERSION = "1.0"

VOCCategory = Literal["Difficulty", "Balance", "Strategy", "Progression", "Replayability",
                      "UX_UI", "Performance", "Content", "Price", "Other"]
Sentiment = Literal["positive", "negative", "neutral"]
# human: 사람 플레이 테스트, ai: AI 자동 플레이 테스트, gameplay_telemetry: 플레이 이벤트/Athena 분석,
# competitor_review: 경쟁 게임 Steam 리뷰, store_page: 경쟁 게임 상점 설명
SourceType = Literal["human", "ai", "gameplay_telemetry", "competitor_review", "store_page", "other"]
Status = Literal["success", "partial", "failed"]
EvidenceType = Literal["metric", "sample_size", "review_id", "query", "note"]

# 자사 게임의 검증된 사실로 쓸 수 없는 출처(경쟁사 = 가설, AI 플레이 = 고객 만족도 아님)
NON_CLAIM_SOURCES = {"competitor_review", "store_page", "ai"}


class Evidence(BaseModel):
    """인사이트 근거. 실제 계산 수치, 표본 크기, 리뷰 ID, 쿼리 등."""
    model_config = ConfigDict(extra="allow")
    type: EvidenceType
    value: Union[str, int, float]
    description: Optional[str] = None
    app_id: Optional[int] = None


class Insight(BaseModel):
    """Customer/Market Agent가 공통으로 사용하는 인사이트 항목."""
    model_config = ConfigDict(extra="forbid")
    insight_id: str = Field(min_length=1, max_length=120)
    source_type: SourceType
    category: VOCCategory
    sentiment: Sentiment
    finding: str = Field(min_length=1)
    evidence: list[Evidence] = Field(min_length=1)
    recommendation: str = ""
    marketing_eligible: bool = False

    @model_validator(mode="after")
    def _claim_rules(self):
        if self.marketing_eligible and self.source_type in NON_CLAIM_SOURCES:
            raise ValueError(f"source_type '{self.source_type}' cannot be marketing_eligible "
                             "(competitor data is a hypothesis; AI play results are not customer satisfaction)")
        return self


class DataSource(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(min_length=1)
    type: str = Field(min_length=1, description="api, athena, file, mock 등")
    uri: Optional[str] = None
    record_count: Optional[int] = Field(default=None, ge=0)
    collected_at: Optional[str] = None


class AgentResult(BaseModel):
    """Customer/Market Agent 공통 최상위 구조. metrics 내부는 Agent별 자유 형식."""
    model_config = ConfigDict(extra="allow")
    schema_version: Literal["1.0"]
    agent_name: str = Field(min_length=1)
    generated_at: AwareDatetime
    status: Status
    demo: bool
    run_id: Optional[str] = None
    data_sources: list[DataSource]
    summary: str
    metrics: dict[str, Any]
    insights: list[Insight]
    limitations: list[str]

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [i.insight_id for i in self.insights]
        if len(ids) != len(set(ids)):
            raise ValueError("insight_id must be unique within a document")
        return self


class CustomerInsightReport(AgentResult):
    """팀원 Customer Agent 결과. 사람(human)과 AI(ai) 테스트 결과는 source_type으로 구분한다."""
    agent_name: Literal["customer_agent"]

    @model_validator(mode="after")
    def _customer_sources(self):
        bad = [i.insight_id for i in self.insights if i.source_type in ("competitor_review", "store_page")]
        if bad:
            raise ValueError(f"customer insights must not use competitor source_type: {bad}")
        return self


class MarketInsightReport(AgentResult):
    """Market Intelligence Agent 결과. 경쟁사 분석은 마케팅 가설로만 사용한다."""
    agent_name: Literal["market_agent"]

    @model_validator(mode="after")
    def _market_sources(self):
        bad = [i.insight_id for i in self.insights if i.source_type not in ("competitor_review", "store_page")]
        if bad:
            raise ValueError(f"market insights must be competitor_review/store_page: {bad}")
        return self


class TrendCandidate(BaseModel):
    model_config = ConfigDict(extra="allow")
    keyword: str = Field(min_length=1)
    source: str
    trend_type: str
    region: str
    collected_at: AwareDatetime
    published_at: Optional[str] = None
    popularity_raw: Optional[str] = None
    source_url: Optional[str] = None


class TrendReport(AgentResult):
    """trends/latest.json. 수집된 후보는 metrics.candidates에 그대로 보관한다."""
    agent_name: Literal["trend_collector"]

    @model_validator(mode="after")
    def _candidates(self):
        for row in self.metrics.get("candidates", []):
            TrendCandidate.model_validate(row)
        return self


class ReferencePost(BaseModel):
    """네이버 카페·블로그 참고 글 한 건. 작성자·카페 이름은 담지 않는다."""
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    source: Literal["naver_cafe", "naver_blog"]
    query: str
    title: str = Field(min_length=1)
    snippet: str = Field(description="본문 요약(해시태그 제거, 전체 본문 아님)")
    url: Optional[str] = None
    published_at: Optional[str] = Field(default=None, description="블로그 작성일 YYYYMMDD. 카페 글은 없음")


class ReferenceReport(AgentResult):
    """references/latest.json. 포스팅 초안 참고 글은 metrics.posts에 보관한다(유행 표현 자료 아님)."""
    agent_name: Literal["reference_collector"]

    @model_validator(mode="after")
    def _posts(self):
        posts = self.metrics.get("posts", [])
        for row in posts:
            ReferencePost.model_validate(row)
        ids = [row["id"] for row in posts]
        if len(ids) != len(set(ids)):
            raise ValueError("reference post ids must be unique")
        return self


# ---------- Trend Marketing Agent 출력 ----------

class InputRef(BaseModel):
    """Marketing Agent가 사용한 입력 문서의 출처."""
    agent_name: str
    generated_at: AwareDatetime
    run_id: Optional[str] = None
    demo: bool
    location: str


class Post(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1)
    hashtags: list[str]
    trend_candidate_ids: list[int] = []
    insight_refs: list[str] = []
    feature_refs: list[int] = Field(default=[], description="config/game_info.json verified_features 인덱스")
    llm_slang: list[str] = Field(default=[], description="수집 근거 없이 LLM이 자기 지식으로 넣은 게이머 유행어(사람 확인 필요)")

    @model_validator(mode="after")
    def _hashtags(self):
        if any(not h.startswith("#") or len(h) < 2 for h in self.hashtags):
            raise ValueError("hashtags must start with '#'")
        return self


class Posts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instagram: Post
    x: Post
    steam: Post


class UsedInsight(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: str = Field(description="<source_agent>:<insight_id>")
    insight_id: str
    source_agent: str
    source_type: SourceType
    usage: Literal["claim", "hypothesis", "targeting"]

    @model_validator(mode="after")
    def _usage(self):
        if self.usage == "claim" and self.source_type in NON_CLAIM_SOURCES:
            raise ValueError(f"{self.ref}: {self.source_type} insight cannot be used as a claim")
        return self


class RankedKeyword(BaseModel):
    model_config = ConfigDict(extra="allow")
    candidate_id: int
    keyword: str
    source: str
    relevance: float = Field(ge=0, le=100)
    customer_fit: float = Field(ge=0, le=100)
    popularity_score: Optional[float] = Field(default=None, ge=0, le=100)
    score: float


class Strategy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1)
    rationale: str = ""
    insight_refs: list[str] = []


class TargetAudience(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segment: str = Field(min_length=1)
    rationale: str = ""
    insight_refs: list[str] = []


class MarketingReport(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: Literal["1.0"]
    agent_name: Literal["marketing_agent"]
    generated_at: AwareDatetime
    status: Status
    review_status: Literal["draft_requires_human_review"]
    demo: bool
    run_id: Optional[str] = None
    region: str
    inputs: dict[str, Optional[InputRef]]
    data_sources: list[DataSource]
    summary: str
    target_audience: TargetAudience
    strategy: Strategy
    keyword_scoring: dict[str, Any]
    ranked_keywords: list[RankedKeyword]
    posts: Posts
    used_insights: list[UsedInsight]
    warnings: list[str]
    limitations: list[str]

    @model_validator(mode="after")
    def _traceability(self):
        used = {u.ref for u in self.used_insights}
        cited = set(self.strategy.insight_refs) | set(self.target_audience.insight_refs)
        for post in (self.posts.instagram, self.posts.x, self.posts.steam):
            cited |= set(post.insight_refs)
        if cited - used:
            raise ValueError(f"cited insight refs missing from used_insights: {sorted(cited - used)}")
        allowed = {k.candidate_id for k in self.ranked_keywords}
        for post in (self.posts.instagram, self.posts.x, self.posts.steam):
            if not set(post.trend_candidate_ids) <= allowed:
                raise ValueError("posts may only cite ranked trend candidates")
        if any(i.demo != self.demo for i in self.inputs.values() if i):
            raise ValueError("demo and real inputs must not be mixed")
        return self


MODELS = {
    "common_insight": Insight,
    "customer": CustomerInsightReport,
    "market": MarketInsightReport,
    "trends": TrendReport,
    "references": ReferenceReport,
    "marketing": MarketingReport,
}
SCHEMA_FILES = {
    "common_insight": "common_insight.schema.json",
    "customer": "customer_insight.schema.json",
    "market": "market_insight.schema.json",
    "trends": "trend_report.schema.json",
    "references": "reference_report.schema.json",
    "marketing": "marketing_report.schema.json",
}


class SchemaError(ValueError):
    pass


def validate(kind, document):
    """문서를 규격으로 검증한다. 원본 dict를 그대로 반환하며 실패 시 SchemaError."""
    try:
        MODELS[kind].model_validate(document)
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(map(str, e['loc'])) or '<root>'}: {e['msg']}" for e in exc.errors()[:10])
        raise SchemaError(f"{kind} schema validation failed: {details}") from None
    return document


def json_schema(kind):
    schema = MODELS[kind].model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = SCHEMA_FILES[kind]
    return schema


def export(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for kind, name in SCHEMA_FILES.items():
        (directory / name).write_text(json.dumps(json_schema(kind), ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8")


def _cli(argv):
    from .common import ROOT
    if argv[:1] == ["export"]:
        export(ROOT / "schemas")
        print("Exported:", ", ".join(SCHEMA_FILES.values()))
        return 0
    if len(argv) == 3 and argv[0] == "validate" and argv[1] in MODELS:
        try:
            validate(argv[1], json.loads(Path(argv[2]).read_text(encoding="utf-8")))
        except (SchemaError, json.JSONDecodeError, OSError) as exc:
            print(f"INVALID: {exc}", file=sys.stderr)
            return 1
        print(f"VALID: {argv[2]} ({argv[1]})")
        return 0
    print("usage: python -m tools.schemas export | validate {%s} FILE" % ",".join(MODELS), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
