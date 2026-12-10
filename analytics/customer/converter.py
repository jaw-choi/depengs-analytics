"""Convert internal detailed analysis to the shared Customer contract.

Findings must already be source-separated, evidence-backed contract insights.
This module performs no LLM calls and invents no findings or marketing claims.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from .validation import ContractError, validate_report

METRIC_SECTIONS = (
    "game_profile", "analysis_context", "identity_model", "coverage",
    "common_metrics", "game_specific_metrics", "player_feedback",
    "audience_segments", "behavior_feedback_comparisons", "evidence_index", "data_gaps",
)


def convert_detail(detail: dict, *, data_sources: list[dict], summary: str,
                   demo: bool, status: str, run_id: str | None = None,
                   generated_at: str | None = None) -> dict:
    if not isinstance(detail, dict):
        raise ContractError("detail must be an object")
    if detail.get("schema_version") != "1.1.0":
        raise ContractError("unsupported internal schema_version; expected 1.1.0")
    if type(demo) is not bool:
        raise ContractError("demo must be an explicit boolean")
    for section in METRIC_SECTIONS:
        if section not in detail:
            raise ContractError(f"missing internal section: {section}")
        expected = list if section in {"audience_segments", "behavior_feedback_comparisons", "evidence_index"} else dict
        if not isinstance(detail[section], expected):
            raise ContractError(f"invalid internal section type: {section}")
    now = datetime.now(timezone.utc)
    result = {
        "schema_version": "1.0",
        "agent_name": "customer_agent",
        "generated_at": generated_at if generated_at is not None else now.isoformat(),
        "status": status,
        "demo": demo,
        "run_id": run_id if run_id is not None else f"{now:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}",
        "data_sources": deepcopy(data_sources),
        "summary": summary,
        "metrics": {key: deepcopy(detail[key]) for key in METRIC_SECTIONS},
        "insights": deepcopy(detail.get("findings", [])),
        "limitations": deepcopy(detail.get("limitations", [])),
    }
    if demo:
        result["summary"] = "[MOCK] " + summary.removeprefix("[MOCK] ")
        result["limitations"].append("Mock data for local development only; not real customer findings.")
    validate_report(result)
    return result
