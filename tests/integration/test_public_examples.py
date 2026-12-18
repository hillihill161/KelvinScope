"""Public regression cases shipped with the repository."""

import json
import re
from pathlib import Path

import numpy as np
import pytest

from kelvinscope.cli import main
from kelvinscope.dc import DCError, solve_project

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "examples/fem/KS-Layers"


def config(name):
    return json.loads((ROOT / f"examples/dc/{name}.json").read_text("utf8"))


def test_adaptive_optimization_and_comparison(tmp_path):
    revision = ROOT / "examples/revision"
    cfg = json.loads((revision / "config.json").read_bytes())
    cfg.update(steps_mm=[0.25], adaptive_vertices=[1500, 2500, 4500])
    job = tmp_path / "config.json"
    job.write_text(json.dumps(cfg), "utf8")
    opt = tmp_path / "opt"
    assert main(["optimize", str(revision / "before"), "--config", str(job), "-o", str(opt)]) == 0
    args = ["compare", str(revision / "before"), str(revision / "after"),
            "--config", str(opt / "config.json"), "--recommendation", str(opt / "recommended.json")]
    out = tmp_path / "compare"
    assert main([*args, "-o", str(out)]) == 0
    result = json.loads((out / "comparison.json").read_bytes())
    assert result["stable"] and result["track_counts"] == {"modified": 1}
    for levels in result["groups"][0]["levels"]:
        assert [r["vertices"] for r in levels[-3:]] == cfg["adaptive_vertices"]
        assert levels[-1]["span_change"] <= 0.01
    assert result["rows"][1]["original_signed_ma"] == pytest.approx(200)
    assert result["rows"][1]["actual_gain_ma"] > 0
    mixed = tmp_path / "mixed"
    assert main([*args, "--refine-mm", "0.1", "-o", str(mixed)]) == 2
    assert json.loads((mixed / "diagnostics.json").read_bytes())["code"] == "MESH_STEP"


def test_public_dual_response():
    result = solve_project(PUBLIC, config("dual"))
    assert result["status"] == "stable"
    assert result["order"] == ["A", "B"]
    level = result["levels"][-1]
    np.testing.assert_allclose(level["matrix"], [[1.04, 0.04], [0.04, 1.04]])
    case = next(item for item in level["cases"] if item["actual_a"] == [0, 5])
    assert case["indicated_a"] == pytest.approx([0.2, 5.2])


def test_public_k01_bar_matches_analytic_reference():
    board = ROOT / "examples/fem/K01-Bar"
    cfg = json.loads((ROOT / "examples/dc/bar.json").read_text("utf8"))
    fvm = solve_project(board, cfg)
    fem = solve_project(board, {**cfg, "engine": "fem"})
    for result in (fvm, fem):
        assert result["status"] in ("verified", "stable")
        assert result["levels"][-1]["r_ohm"] == pytest.approx(0.0005, rel=0.02)


@pytest.mark.parametrize(
    "name,diagnostic", [("open", "OPEN"), ("unfilled", "NO_POURED")]
)
def test_public_fault_cases_remain_rejected(name, diagnostic):
    with pytest.raises(DCError, match=diagnostic):
        solve_project(PUBLIC, config(name))


def test_public_optimize_compare_roundtrip(tmp_path):
    cfg = config("optimize")
    cfg["optimization"].update(radius_mm=2, step_mm=1, refine=1, top=3)
    config_path = tmp_path / "public.json"
    config_path.write_text(json.dumps(cfg), "utf8")
    optimized = tmp_path / "optimized"
    assert (
        main(
            [
                "optimize",
                str(PUBLIC),
                "--config",
                str(config_path),
                "-o",
                str(optimized),
            ]
        )
        == 0
    )

    compared = tmp_path / "compared"
    assert (
        main(
            [
                "compare",
                str(PUBLIC),
                str(PUBLIC),
                "--config",
                str(optimized / "config.json"),
                "--recommendation",
                str(optimized / "recommended.json"),
                "-o",
                str(compared),
            ]
        )
        == 0
    )
    result = json.loads((compared / "comparison.json").read_text("utf8"))
    assert result["stable"] and result["rows"]


def test_public_example_eprj3_client_completeness():
    """确保公开示例中的 .eprj3 均满足嘉立创 EDA 4.1.126 可直接打开显示的完整结构。"""
    hex16 = re.compile(r"^[0-9a-f]{16}$")
    entries = sorted((ROOT / "examples").rglob("*.eprj3"))
    assert len(entries) >= 4
    pad_required = {
        "groupId",
        "locked",
        "zIndex",
        "specialPad",
        "padOffsetX",
        "padOffsetY",
        "relativeAngle",
        "padType",
        "topSolderExpansion",
        "bottomSolderExpansion",
        "topPasteExpansion",
        "bottomPasteExpansion",
        "connectMode",
        "spokeSpace",
        "spokeWidth",
        "spokeAngle",
        "padLen",
    }
    fill_required = {"groupId", "locked", "zIndex", "width", "fillStyle", "path"}
    line_required = {"groupId", "locked", "zIndex", "startX", "startY", "endX", "endY", "width"}

    for entry in entries:
        proj_dir = entry.parent
        manifest = json.loads(entry.read_text("utf8"))
        assert manifest.get("format") == "folder", entry
        profile = manifest.get("profile") or {}
        boards = profile.get("boards") or {}
        schematics = profile.get("schematics") or {}
        sheets = profile.get("sheets") or {}
        pcbs = profile.get("pcbs") or {}
        assert boards and schematics and sheets and pcbs, f"{entry} 缺少板/原理图/图页/PCB 清单"

        for sch_uuid, sch in schematics.items():
            assert hex16.match(sch_uuid), f"{entry} 非 16 位 hex 原理图 UUID: {sch_uuid}"
            sch_name = sch.get("name")
            assert sch_name and (proj_dir / "sch" / sch_name / f"{sch_name}.ecfg").is_file()
        for sheet_uuid, sheet in sheets.items():
            assert hex16.match(sheet_uuid), f"{entry} 非 16 位 hex 图页 UUID: {sheet_uuid}"
            sch = schematics[sheet["schematic_uuid"]]
            assert (proj_dir / "sch" / sch["name"] / f"{sheet['title']}.esch2").is_file()

        assert any(p.get("board") in boards for p in pcbs.values()), f"{entry} 无绑定到 Board 的 PCB"
        for pcb_uuid, pcb in pcbs.items():
            assert hex16.match(pcb_uuid), f"{entry} 非 16 位 hex PCB UUID: {pcb_uuid}"
            assert pcb.get("uuid") == pcb_uuid, f"{entry} PCB uuid 不一致"
            title = pcb.get("title")
            assert title, f"{entry} PCB 缺少 title"
            epcb = proj_dir / "pcb" / f"{title}.epcb2"
            assert epcb.is_file(), f"{entry} 缺少对应文件 {epcb}"

            lines = [line for line in epcb.read_text("utf8").splitlines() if line.strip()]
            assert lines, f"{epcb} 为空"
            # 解析并校验每个记录行（不依赖结尾多余分隔符）
            records = []
            for idx, line in enumerate(lines, start=1):
                raw = line.removesuffix("|")
                assert "||" in raw, f"{epcb}:{idx} 缺少记录分隔符 ||"
                head_s, body_s = raw.split("||", 1)
                head = json.loads(head_s)
                body = json.loads(body_s) if body_s else {}
                records.append((head, body))

            doc_head, doc_body = records[0]
            assert doc_head.get("type") == "DOCHEAD" and doc_body.get("docType") == "PCB"
            assert doc_body.get("uuid") == pcb_uuid
            assert hex16.match(str(doc_body.get("client", ""))), f"{epcb} DOCHEAD.client 非 16 位 hex"

            types = {head["type"] for head, _ in records}
            assert {"META", "CANVAS", "LAYER"} <= types, f"{epcb} 缺少 META/CANVAS/LAYER"
            meta_body = next(body for head, body in records if head["type"] == "META")
            assert meta_body.get("title") == title, f"{epcb} META.title 与文件名不一致"
            assert any(
                head["type"] == "POLY" and body.get("polyType") == "BOARD_OUTLINE"
                for head, body in records
            ), f"{epcb} 缺少 BOARD_OUTLINE POLY"

            declared_nets = {
                json.loads(head["id"])[1]
                for head, _ in records
                if head["type"] == "NET" and isinstance(head.get("id"), str)
            }
            for head, body in records:
                kind = head["type"]
                if kind == "PAD":
                    assert pad_required <= body.keys(), f"{epcb} PAD 缺字段: {pad_required - body.keys()}"
                elif kind == "FILL":
                    assert fill_required <= body.keys(), f"{epcb} FILL 缺字段: {fill_required - body.keys()}"
                elif kind == "LINE":
                    assert line_required <= body.keys(), f"{epcb} LINE 缺字段: {line_required - body.keys()}"
                if kind in ("PAD", "FILL", "LINE") and body.get("netName"):
                    assert body["netName"] in declared_nets, f"{epcb} 未声明网络 {body['netName']}"

    # 校验公开示例配置中的 pcb 字段均与目标工程清单中的实际 title 一致
    checks = [
        (ROOT / "examples/fem/K01-Bar/K01-Bar.eprj3", ROOT / "examples/dc/bar.json"),
        (ROOT / "examples/revision/before/revision.eprj3", ROOT / "examples/revision/config.json"),
        (ROOT / "examples/revision/after/revision.eprj3", ROOT / "examples/revision/config.json"),
    ]
    for eprj3_path, cfg_path in checks:
        manifest = json.loads(eprj3_path.read_text("utf8"))
        titles = {p["title"] for p in manifest["profile"]["pcbs"].values()}
        cfg = json.loads(cfg_path.read_text("utf8"))
        assert cfg["pcb"] in titles, f"{cfg_path} 的 pcb={cfg['pcb']!r} 不在 {titles} 中"
