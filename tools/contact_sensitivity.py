"""Create an evidence-gated contact sensitivity delivery bundle.

This command performs the preflight and writes a blocked, reproducible bundle
when contact data is missing.  It never invents a parameter range and never
modifies the ideal-contact baseline.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from kelvinscope.dc.contact_sensitivity import (
    REQUIRED_PARAMETERS,
    SCHEMA,
    assess_evidence,
    blocked_result,
    load_json,
    sha256_file,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _write(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


def _baseline_summary(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {
        "path": _relative(path),
        "sha256": sha256_file(path),
        "status": "preserved",
        "role": "ideal_contact_baseline",
    }
    data = load_json(path)
    result.update(
        {
            "schema": data.get("schema"),
            "version": data.get("version"),
            "solver_status": data.get("status"),
            "input_sha256": data.get("settings", {}).get("input_sha256"),
            "assumption_contact": data.get("settings", {}).get("origins", {}).get("contact"),
            "checks": data.get("checks"),
            "levels": [
                {
                    key: level.get(key)
                    for key in (
                        "step_mm",
                        "nodes",
                        "cells",
                        "relative_change",
                        "max_kcl_per_a",
                        "imbalance_per_a",
                        "power_relative_error",
                    )
                }
                for level in data.get("levels", [])
                if isinstance(level, dict)
            ],
            "last_matrix": (
                data.get("levels", [])[-1].get("matrix")
                if data.get("levels") and isinstance(data["levels"][-1], dict)
                else None
            ),
        }
    )
    return result


def _verify_sources(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    """Verify source paths and digests from the evidence inventory."""

    repo_root = PROJECT_ROOT.parent
    verified: list[dict[str, Any]] = []
    for item in evidence.get("sources", []):
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            verified.append({"id": item.get("id") if isinstance(item, dict) else None, "status": "invalid"})
            continue
        path = Path(item["path"])
        if not path.is_absolute():
            path = repo_root / path
        row = {"id": item.get("id"), "path": item["path"]}
        if not path.is_file():
            row["status"] = "missing"
            verified.append(row)
            continue
        actual = sha256_file(path)
        expected = item.get("sha256")
        row.update(
            {
                "status": "verified" if expected == actual else "hash_mismatch",
                "sha256": actual,
                "expected_sha256": expected,
            }
        )
        verified.append(row)
    return verified


def _scan_config(evidence: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "status": "blocked_missing_evidence",
        "input": {
            "evidence_file": "input_basis.json",
            "baseline": baseline["path"],
            "baseline_sha256": baseline["sha256"],
        },
        "parameters": {
            parameter: {
                "unit": {"weld_contact_area": "mm2", "terminal_position": "mm", "contact_resistance": "ohm"}[parameter],
                "range": None,
                "source_reference": None,
                "required_before_scan": True,
            }
            for parameter in REQUIRED_PARAMETERS
        },
        "mesh": {
            "steps_mm": None,
            "stability_limit": None,
            "conservation_limit": None,
            "reason": "接触参数范围未获证，禁止复制基准网格设置作为新工况范围",
        },
        "comparison": {
            "baseline": "独立理想接触结果",
            "outputs": [
                "sampling_readings",
                "response_matrix",
                "error_contribution",
                "candidate_ranking",
                "recommended_point_movement",
                "conclusion_flip",
            ],
            "status": "not_run",
        },
    }


def _report(
    evidence: dict[str, Any], assessment: dict[str, Any], baseline: dict[str, Any]
) -> str:
    missing = assessment.get("missing", [])
    rejected = assessment.get("rejected_records", [])
    lines = [
        "# 接触参数敏感性分析 · 证据门禁报告",
        "",
        "> 状态：**已阻断定量扫描**。当前资料不足以给焊接接触面积、端头位置或接触电阻定义可追溯范围。",
        "",
        "## 结论",
        "",
        "现有工程几何可以作为焊盘和铜区的名义几何输入，但不能替代实际焊料覆盖、器件端头贴合位置或端头界面电阻。配置中的 `contact_mm` 属于模型假设，分流器标称阻值也不等于端头界面接触电阻，两者均未通过本报告的实测证据门禁。",
        "",
        "因此本轮没有生成参数范围、工况网格、采样读数、响应矩阵变化、误差贡献、候选排名、推荐点移动或结论翻转。没有把模型范围扫描写成实板校准。",
        "",
        "## 输入依据",
        "",
        f"- 证据清单 schema：`{evidence.get('schema')}`。",
        f"- 证据门禁：`{assessment.get('status')}`。",
        f"- 理想接触基准：`{baseline['path']}`，SHA-256 `{baseline['sha256']}`，原文件未覆盖。",
        f"- 基准求解状态：`{baseline.get('solver_status')}`。基准自身的网格和守恒检查保留在 `raw_results.json` 的 `baseline` 字段。",
        "- 输入来源哈希核验：" + ", ".join(
            f"{row.get('id')}={row.get('status')}" for row in assessment.get("source_verification", [])
        ) + "。",
        "",
        "已提供的输入来源中未包含可追溯的焊点接触面积、端头实际位置或四线界面接触电阻实测记录；相关已知假设已单列于 `known_assumptions`，不作为实测输入采信。",
        "",
        "## 缺失数据",
        "",
    ]
    for item in missing:
        terminals = "、".join(item.get("terminals", [])) or "所有要求端子"
        lines.append(f"- `{item.get('parameter')}`（单位 `{item.get('unit')}`）：{terminals}。{item.get('reason')}。")
    lines.extend(
        [
            "",
            "可追溯实测 records 为 0 条，拒绝候选记录为 " + str(len(rejected)) + " 条。已知假设单独列在 `known_assumptions`，没有伪装成待审实测记录。拒绝原因保存在 `raw_results.json` 的证据评估中。",
            "",
            "## 建议测量条件",
            "",
            "1. 对每个实际分流器端子记录焊料覆盖的面积或边界坐标。建议使用 X-ray、截面或可溯源的焊点计量，坐标与工程板坐标一致，给出板号、端子、单位、不确定度和原始文件哈希。",
            "2. 记录器件端头相对焊盘的实际位置、旋转、偏移和贴合方向。至少保留显微或 X-ray 原图、标尺和坐标转换。",
            "3. 使用四线或 Kelvin 方法测量端头界面电阻。应与分流器本体电阻去耦，记录测试电流、极性、温度、仪表校准、重复次数和原始波形或读数。",
            "4. 至少覆盖本次分析所绑定的板号、位号、焊盘和装配批次。单一标称阻值、数据手册阻值或 PCB pad 面积不能单独作为接触电阻证据。",
            "",
            "## 后续进入门槛",
            "",
            "只有当每个要求端子都具备上述三类参数的可追溯记录，且每条记录都有 `source.path`、`source.sha256`、`method`、`unit`、`uncertainty`、温度和测试条件后，才允许填写 `scan_config.json` 的 `range`。范围必须由观测值和不确定度导出，不能手工填入宽泛上下限。",
            "",
            "通过门槛后再独立运行每个接触参数及联合工况，复用同一激励和候选点域，比较读数、响应矩阵、误差贡献、候选排名和推荐点移动。每个参数工况必须重新检查网格收敛、电流守恒和功率守恒，并把离散误差与接触参数差异分开。排名或推荐点发生反转时标为“对该假设敏感”。",
            "",
            "## 文件",
            "",
            "- `input_basis.json`：输入来源、已知假设、缺失项和测量门槛。",
            "- `parameter_schema.json`：后续可接受的参数记录格式，不含任何默认数值范围。",
            "- `scan_config.json`：本轮阻断的扫描配置，参数范围保持为空。",
            "- `raw_results.json`：阻断状态、基准摘要和未运行的检查项。",
            "- `../../src/kelvinscope/dc/contact_sensitivity.py`：证据门禁实现。",
            "- `../../tools/contact_sensitivity.py`：可复现的证据核验和阻断包生成命令。",
        ]
    )
    return "\n".join(lines) + "\n"


def run(evidence_path: Path, baseline_path: Path, output: Path) -> dict[str, Any]:
    evidence = load_json(evidence_path)
    assessment = assess_evidence(evidence)
    assessment["source_verification"] = _verify_sources(evidence)
    baseline = _baseline_summary(baseline_path)
    output.mkdir(parents=True, exist_ok=True)
    _write(output / "evidence_assessment.json", assessment)
    _write(output / "scan_config.json", _scan_config(evidence, baseline))
    result = blocked_result(evidence=evidence, assessment=assessment, baseline=baseline)
    _write(output / "raw_results.json", result)
    (output / "report.md").write_text(_report(evidence, assessment, baseline), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成接触敏感性证据门禁报告")
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    result = run(args.evidence, args.baseline, args.output)
    print(json.dumps({"status": result["status"], "output": str(args.output)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

