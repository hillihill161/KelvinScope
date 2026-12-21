"""Evidence gate for contact-parameter sensitivity studies.

The DC solver currently has an ideal equipotential contact model.  This module
keeps a contact study from silently turning assumed pad rectangles or nominal
shunt values into measured solder-interface parameters.  It deliberately does
not provide a numerical scan when the evidence gate is closed.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

SCHEMA = "kelvinscope.contact_sensitivity.1"
EVIDENCE_SCHEMA = "kelvinscope.contact_evidence.1"
REQUIRED_PARAMETERS = (
    "weld_contact_area",
    "terminal_position",
    "contact_resistance",
)

_PARAMETER_UNITS = {
    "weld_contact_area": "mm2",
    "terminal_position": "mm",
    "contact_resistance": "ohm",
}
_MEASURED_KINDS = {
    "measurement",
    "metrology",
    "xray",
    "cross_section",
    "manufacturer_measurement",
}
_UNTRUSTED_KINDS = {"assumption", "model", "synthetic", "nominal", "unknown"}


class ContactSensitivityBlocked(ValueError):
    """Raised when a requested quantitative scan lacks admissible evidence."""

    def __init__(self, message: str, *, assessment: dict[str, Any] | None = None):
        self.assessment = assessment
        super().__init__(message)


def sha256_file(path: str | Path) -> str:
    """Return the SHA-256 digest of a provenance file."""

    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: str | Path) -> dict[str, Any]:
    """Load a JSON object with an explicit UTF-8 boundary."""

    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise TypeError(f"{path} 必须是 JSON 对象")
    return value


def _source(record: dict[str, Any]) -> dict[str, Any]:
    value = record.get("source")
    return value if isinstance(value, dict) else {}


def _record_reasons(
    record: dict[str, Any], *, parameter: str, terminals: list[str]
) -> list[str]:
    reasons: list[str] = []
    source = _source(record)
    kind = str(source.get("kind", "unknown"))
    if kind in _UNTRUSTED_KINDS or kind not in _MEASURED_KINDS:
        reasons.append("来源不是可追溯实测或制造计量记录")
    if record.get("measured") is not True:
        reasons.append("缺少 measured=true")
    if record.get("unit") != _PARAMETER_UNITS[parameter]:
        reasons.append(f"单位必须为 {_PARAMETER_UNITS[parameter]}")
    terminal = record.get("terminal")
    if not isinstance(terminal, str) or not terminal.strip():
        reasons.append("缺少 terminal")
    elif terminals and terminal not in terminals:
        reasons.append("terminal 不在本次板的要求清单中")
    if not source.get("path"):
        reasons.append("缺少原始文件 path")
    digest = source.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        reasons.append("sha256 必须是 64 位十六进制摘要")
    if not record.get("method"):
        reasons.append("缺少测量或计量方法")
    if record.get("uncertainty") is None:
        reasons.append("缺少不确定度")
    if record.get("temperature") is None:
        reasons.append("缺少测量温度或温度范围")
    if not record.get("test_conditions"):
        reasons.append("缺少测试条件")
    if not any(key in record for key in ("value", "values", "range")):
        reasons.append("缺少 value、values 或 range")
    if parameter == "contact_resistance" and record.get("method") not in {
        "four_wire",
        "kelvin",
        "four_terminal",
    }:
        reasons.append("接触电阻需要四线或 Kelvin 测量方法")
    if parameter == "weld_contact_area" and record.get("method") not in {
        "xray",
        "cross_section",
        "optical_metrology",
        "solder_mask_metrology",
    }:
        reasons.append("焊接接触面积需要焊点计量、X-ray 或截面方法")
    return reasons


def assess_evidence(bundle: dict[str, Any]) -> dict[str, Any]:
    """Assess whether a contact scan has evidence for every required terminal.

    A nominal PCB pad geometry, an assumed ``contact_mm`` rectangle, or a
    shunt's nominal resistance never satisfies this check.  The return value is
    JSON serialisable and is intended to be embedded in the delivery report.
    """

    if not isinstance(bundle, dict):
        raise TypeError("证据清单必须是 JSON 对象")
    records = bundle.get("records", [])
    if not isinstance(records, list):
        raise TypeError("records 必须是数组")
    declared_terminals = bundle.get("terminals")
    if declared_terminals is None and isinstance(bundle.get("board"), dict):
        declared_terminals = bundle["board"].get("terminals", [])
    terminals = [x for x in (declared_terminals or []) if isinstance(x, str)]
    required = bundle.get("required_parameters", list(REQUIRED_PARAMETERS))
    if not isinstance(required, list) or not all(
        isinstance(x, str) and x in REQUIRED_PARAMETERS for x in required
    ):
        raise ValueError("required_parameters 只能包含受支持的参数")

    rejected: list[dict[str, Any]] = []
    accepted: list[dict[str, Any]] = []
    by_parameter: dict[str, list[dict[str, Any]]] = {x: [] for x in required}
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            rejected.append({"index": index, "reasons": ["记录必须是对象"]})
            continue
        parameter = record.get("parameter")
        if parameter not in required:
            rejected.append(
                {
                    "index": index,
                    "parameter": parameter,
                    "reasons": ["参数不在本次扫描要求中"],
                }
            )
            continue
        reasons = _record_reasons(record, parameter=parameter, terminals=terminals)
        item = {"index": index, "parameter": parameter, "terminal": record.get("terminal"), "reasons": reasons}
        if reasons:
            rejected.append(item)
        else:
            accepted.append(item)
            by_parameter[parameter].append(record)

    parameters: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for parameter in required:
        entries = by_parameter[parameter]
        covered = {entry.get("terminal") for entry in entries}
        missing_terminals = [terminal for terminal in terminals if terminal not in covered]
        if not entries or not terminals:
            missing_terminals = list(terminals)
        status = "ready" if entries and terminals and not missing_terminals else "missing"
        item = {
            "parameter": parameter,
            "unit": _PARAMETER_UNITS[parameter],
            "status": status,
            "accepted_records": len(entries),
            "missing_terminals": missing_terminals,
        }
        parameters.append(item)
        if status != "ready":
            missing.append(
                {
                    "parameter": parameter,
                    "unit": _PARAMETER_UNITS[parameter],
                    "terminals": missing_terminals,
                    "reason": "没有覆盖全部端子的可追溯实测范围",
                }
            )

    ready = not missing and bool(required) and bool(terminals)
    return {
        "schema": EVIDENCE_SCHEMA,
        "status": "ready" if ready else "blocked_missing_evidence",
        "ready": ready,
        "required_parameters": required,
        "required_terminals": terminals,
        "parameters": parameters,
        "accepted_records": accepted,
        "rejected_records": rejected,
        "missing": missing,
    }


def require_scan_ready(assessment: dict[str, Any]) -> None:
    """Stop before any numerical scan unless the evidence gate is open."""

    if not assessment.get("ready"):
        raise ContactSensitivityBlocked(
            "接触参数证据不足，已停止定量扫描，不生成参数范围结果",
            assessment=assessment,
        )


def validate_scan_config(config: dict[str, Any], assessment: dict[str, Any]) -> None:
    """Validate a scan request without accepting unsupported guessed ranges."""

    if not isinstance(config, dict):
        raise TypeError("扫描配置必须是 JSON 对象")
    if config.get("schema") != SCHEMA:
        raise ValueError(f"扫描配置 schema 必须为 {SCHEMA}")
    ranges = config.get("parameter_ranges", {})
    if not isinstance(ranges, dict):
        raise TypeError("parameter_ranges 必须是对象")
    unknown = set(ranges) - set(REQUIRED_PARAMETERS)
    if unknown:
        raise ValueError("存在未知接触参数: " + ", ".join(sorted(unknown)))
    if ranges and not assessment.get("ready"):
        raise ContactSensitivityBlocked(
            "扫描配置包含参数范围，但输入依据尚未通过证据门禁",
            assessment=assessment,
        )


def blocked_result(
    *,
    evidence: dict[str, Any],
    assessment: dict[str, Any],
    baseline: dict[str, Any],
) -> dict[str, Any]:
    """Build an explicit no-result payload for a blocked study."""

    return {
        "schema": SCHEMA,
        "status": "blocked_missing_evidence",
        "quantitative_scan": "not_run",
        "reason": "焊接接触面积、端头位置和接触电阻缺少可追溯实测依据",
        "evidence": {
            "schema": evidence.get("schema"),
            "assessment": assessment,
        },
        "baseline": baseline,
        "results": [],
        "comparisons": [],
        "recommendations": [],
        "flips": [],
        "checks": {
            "contact_parameter_grid": "not_run",
            "grid_stability": "not_run",
            "conservation": "not_run",
            "note": "接触参数范围未获证，不能把基准网格检查外推到未定义的接触工况",
        },
    }


