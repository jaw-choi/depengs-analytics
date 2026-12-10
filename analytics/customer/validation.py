"""Validate the shared schema and Customer-specific contract rules.

Validation establishes consistency, not the truth of collected source data.
Evidence descriptions beginning with ``metrics.`` are checked against metrics.
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from pathlib import Path
import json

from jsonschema import Draft202012Validator, FormatChecker

CONTRACT_DIR = Path(__file__).parent / "contracts"
SCHEMA = json.loads((CONTRACT_DIR / "customer_insight.schema.json").read_text(encoding="utf-8"))
SCHEMA_VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
CUSTOMER_SOURCES = {"human", "ai", "gameplay_telemetry", "other"}


class ContractError(ValueError):
    """The report cannot be handed to the marketing consumer."""


def _nonfinite(value, path="$"):
    if isinstance(value, float) and not math.isfinite(value):
        yield f"{path}: non-finite numbers are not valid JSON"
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _nonfinite(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _nonfinite(child, f"{path}[{index}]")


def _timestamp(value):
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).utcoffset() is not None
    except ValueError:
        return False


def validate_report(report: dict) -> None:
    errors = [f"{'.'.join(map(str, e.absolute_path)) or '$'}: {e.message}"
              for e in SCHEMA_VALIDATOR.iter_errors(report)]
    errors.extend(_nonfinite(report))
    if errors:
        raise ContractError("\n".join(errors))

    if not _timestamp(report["generated_at"]):
        errors.append("generated_at: timezone required")
    run_id = report.get("run_id")
    if run_id is not None and not re.fullmatch(r"[A-Za-z0-9._-]+", run_id):
        errors.append("run_id: only letters, digits, dot, underscore and hyphen allowed")
    if not report["summary"].strip():
        errors.append("summary: must not be blank")
    if report["status"] == "success" and not report["data_sources"]:
        errors.append("success requires at least one data source")
    if not report["demo"] and any(s["type"].lower() == "mock" for s in report["data_sources"]):
        errors.append("mock data source requires demo=true")
    for source in report["data_sources"]:
        if source.get("collected_at") is not None and not _timestamp(source["collected_at"]):
            errors.append("data_sources.collected_at: valid timestamp with timezone required")

    ids = set()
    for insight in report["insights"]:
        label = insight["insight_id"]
        if not label.strip() or label in ids:
            errors.append(f"insight_id: blank or duplicate ID {label!r}")
        ids.add(label)
        if insight["source_type"] not in CUSTOMER_SOURCES:
            errors.append(f"{label}: source_type is not a Customer contract source")
        if not insight["finding"].strip():
            errors.append(f"{label}: finding must not be blank")
        if not isinstance(insight.get("marketing_eligible"), bool):
            errors.append(f"{label}: marketing_eligible must be explicit")
        if insight["source_type"] == "ai" and insight.get("marketing_eligible"):
            errors.append(f"{label}: AI insights must have marketing_eligible=false")
        samples = [e["value"] for e in insight["evidence"] if e["type"] == "sample_size"]
        if insight["source_type"] in {"human", "ai", "gameplay_telemetry"} and not samples:
            errors.append(f"{label}: sample_size evidence required")
        if any(type(n) is not int or n <= 0 for n in samples):
            errors.append(f"{label}: sample_size must be a positive integer")
        for evidence in insight["evidence"]:
            if evidence["type"] == "metric" and (type(evidence["value"]) not in (int, float)):
                errors.append(f"{label}: metric evidence must be numeric")
            ref = evidence.get("description") or ""
            if evidence["type"] == "metric" and ref.startswith("metrics."):
                value = report
                try:
                    for key in ref.split("."):
                        value = value[key]
                except (KeyError, TypeError):
                    errors.append(f"{label}: metric reference not found: {ref}")
                    continue
                if type(value) not in (int, float) or value != evidence["value"]:
                    errors.append(f"{label}: evidence does not match {ref}")
    if errors:
        raise ContractError("\n".join(errors))
