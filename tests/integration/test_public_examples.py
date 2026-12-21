"""Public regression cases shipped with the repository."""

import json
import re
from pathlib import Path

import numpy as np
import pytest

from kelvinscope.api import analyze
from kelvinscope.cli import main
from kelvinscope.dc import DCError, solve_project
from kelvinscope.dc.sampling import settings as validate_differential
from kelvinscope.proof import digest as proof_digest

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "examples/fem/KS-Layers"


def config(name):
    return json.loads((ROOT / f"examples/dc/{name}.json").read_text("utf8"))


@pytest.mark.slow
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


@pytest.mark.slow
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
    assert len(entries) >= 9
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

            assert records and records[0][0].get("type") == "DOCHEAD", (
                f"{epcb} 首条记录不是 DOCHEAD"
            )
            sections = []
            for head, body in records:
                if head.get("type") == "DOCHEAD":
                    sections.append([(head, body)])
                else:
                    sections[-1].append((head, body))

            pcb_sections = [
                sec
                for sec in sections
                if sec[0][1].get("docType") == "PCB" and sec[0][1].get("uuid") == pcb_uuid
            ]
            assert len(pcb_sections) == 1, (
                f"{epcb} 应唯一包含目标 PCB({pcb_uuid}) 文档，实际 {len(pcb_sections)}"
            )
            pcb_records = pcb_sections[0]
            doc_head, doc_body = pcb_records[0]
            assert doc_head.get("type") == "DOCHEAD" and doc_body.get("docType") == "PCB"
            assert doc_body.get("uuid") == pcb_uuid
            assert hex16.match(str(doc_body.get("client", ""))), f"{epcb} DOCHEAD.client 非 16 位 hex"

            pcb_types = {head["type"] for head, _ in pcb_records}
            assert {"META", "CANVAS", "LAYER"} <= pcb_types, f"{epcb} 缺少 META/CANVAS/LAYER"
            meta_body = next(body for head, body in pcb_records if head["type"] == "META")
            assert meta_body.get("title") == title, f"{epcb} META.title 与文件名不一致"
            assert any(
                head["type"] == "POLY" and body.get("polyType") == "BOARD_OUTLINE"
                for head, body in pcb_records
            ), f"{epcb} 缺少 BOARD_OUTLINE POLY"

            declared_nets = {
                json.loads(head["id"])[1]
                for head, _ in pcb_records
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

    # 校验公开示例配置中的 pcb 字段均与目标工程清单中的实际 title 或 uuid 一致
    checks = [
        (ROOT / "examples/fem/K01-Bar/K01-Bar.eprj3", ROOT / "examples/dc/bar.json", False),
        (ROOT / "examples/revision/before/revision.eprj3", ROOT / "examples/revision/config.json", False),
        (ROOT / "examples/revision/after/revision.eprj3", ROOT / "examples/revision/config.json", False),
        (
            ROOT / "examples/showcase/b41-ina219/project/B41 低压功耗与温漂记录仪.eprj3",
            ROOT / "examples/showcase/b41-ina219/config.json",
            True,
        ),
        (
            ROOT / "examples/showcase/b41-ina219/project/B41 低压功耗与温漂记录仪.eprj3",
            ROOT / "examples/showcase/b41-ina219/solve-config.json",
            True,
        ),
        (
            ROOT / "examples/showcase/kelvin-shunt-demo/before/kelvin-shunt-demo.eprj3",
            ROOT / "examples/showcase/kelvin-shunt-demo/config.json",
            False,
        ),
        (
            ROOT / "examples/showcase/kelvin-shunt-demo/before/kelvin-shunt-demo.eprj3",
            ROOT / "examples/showcase/kelvin-shunt-demo/solve-config.json",
            False,
        ),
        (
            ROOT / "examples/showcase/kelvin-shunt-demo/after/kelvin-shunt-demo.eprj3",
            ROOT / "examples/showcase/kelvin-shunt-demo/config.json",
            False,
        ),
        (
            ROOT / "examples/showcase/kelvin-shunt-demo/after/kelvin-shunt-demo.eprj3",
            ROOT / "examples/showcase/kelvin-shunt-demo/solve-config.json",
            False,
        ),
        (
            ROOT / "examples/showcase/dual-shunt-crosstalk/before/dual-shunt-crosstalk.eprj3",
            ROOT / "examples/showcase/dual-shunt-crosstalk/config.json",
            False,
        ),
        (
            ROOT / "examples/showcase/dual-shunt-crosstalk/before/dual-shunt-crosstalk.eprj3",
            ROOT / "examples/showcase/dual-shunt-crosstalk/solve-config.json",
            False,
        ),
        (
            ROOT / "examples/showcase/dual-shunt-crosstalk/after/dual-shunt-crosstalk.eprj3",
            ROOT / "examples/showcase/dual-shunt-crosstalk/config.json",
            False,
        ),
        (
            ROOT / "examples/showcase/dual-shunt-crosstalk/after/dual-shunt-crosstalk.eprj3",
            ROOT / "examples/showcase/dual-shunt-crosstalk/solve-config.json",
            False,
        ),
    ]
    for eprj3_path, cfg_path, allow_uuid in checks:
        manifest = json.loads(eprj3_path.read_text("utf8"))
        pcbs = manifest["profile"]["pcbs"]
        allowed = {p["title"] for p in pcbs.values()} | (set(pcbs) if allow_uuid else set())
        cfg = json.loads(cfg_path.read_text("utf8"))
        assert cfg["pcb"] in allowed, f"{cfg_path} 的 pcb={cfg['pcb']!r} 不在 {allowed} 中"


@pytest.mark.slow
def test_public_showcase_b41_ina219_with_pour_proof():
    """校验公开真实板示范工程 B41 的精确文件清单、同版覆铜凭据解析与配置契约。"""
    showcase = ROOT / "examples/showcase/b41-ina219"
    expected_files = {
        "project/B41 低压功耗与温漂记录仪.eprj3",
        "project/pcb/PCB1.epcb2",
        "project/sch/Schematic1/P1.esch2",
        "project/sch/Schematic1/Schematic1.ecfg",
        "pour-proof.json",
        "config.json",
        "solve-config.json",
        "LICENSE.md",
        "README.md",
    }
    actual_files = {
        path.relative_to(showcase).as_posix()
        for path in showcase.rglob("*")
        if path.is_file()
    }
    assert actual_files == expected_files

    result = analyze(showcase / "project", pour_proof=showcase / "pour-proof.json")
    assert not [d for d in result["project"]["diagnostics"] if d.get("level") == "error"]
    assert len(result["pcbs"]) == 1
    pcb = result["pcbs"][0]
    assert pcb["blocked"] is False
    assert not [d for d in pcb["diagnostics"] if d.get("level") == "error"]
    assert any(d.get("code") == "VERIFIED_POURS" for d in pcb["diagnostics"])
    assert pcb["pour_proof"]["input_sha256"] == proof_digest(result["project"]["files"])

    solve_cfg = json.loads((showcase / "solve-config.json").read_text("utf8"))
    validate_differential(solve_cfg)
    opt_cfg = json.loads((showcase / "config.json").read_text("utf8"))
    assert isinstance(opt_cfg.get("optimization"), dict)
    validate_differential({k: v for k, v in opt_cfg.items() if k != "optimization"})


@pytest.mark.slow
def test_public_showcase_kelvin_shunt_demo_end_to_end(tmp_path):
    """校验原创开尔文采样示范板的文件清单、离线解析、优化与改板对比闭环。"""
    showcase = ROOT / "examples/showcase/kelvin-shunt-demo"
    expected_files = {
        "before/kelvin-shunt-demo.eprj3",
        "before/pcb/PCB1.epcb2",
        "before/sch/Schematic1/P1.esch2",
        "before/sch/Schematic1/Schematic1.ecfg",
        "after/kelvin-shunt-demo.eprj3",
        "after/pcb/PCB1.epcb2",
        "after/sch/Schematic1/P1.esch2",
        "after/sch/Schematic1/Schematic1.ecfg",
        "config.json",
        "solve-config.json",
        "README.md",
    }
    actual_files = {
        path.relative_to(showcase).as_posix()
        for path in showcase.rglob("*")
        if path.is_file()
    }
    assert actual_files == expected_files

    uuids = set()
    for variant in ("before", "after"):
        parsed = analyze(showcase / variant)
        assert not [
            d for d in parsed["project"]["diagnostics"] if d.get("level") == "error"
        ]
        assert len(parsed["pcbs"]) == 1
        pcb = parsed["pcbs"][0]
        assert pcb["blocked"] is False
        assert not [d for d in pcb["diagnostics"] if d.get("level") == "error"]
        uuids.add(pcb["uuid"])
    assert len(uuids) == 1

    solve_cfg = json.loads((showcase / "solve-config.json").read_text("utf8"))
    validate_differential(solve_cfg)
    opt_cfg = json.loads((showcase / "config.json").read_text("utf8"))
    assert isinstance(opt_cfg.get("optimization"), dict)
    validate_differential({k: v for k, v in opt_cfg.items() if k != "optimization"})

    opt_dir = tmp_path / "opt"
    assert (
        main(
            [
                "optimize",
                str(showcase / "before"),
                "--config",
                str(showcase / "config.json"),
                "-o",
                str(opt_dir),
            ]
        )
        == 0
    )
    cmp_dir = tmp_path / "compare"
    assert (
        main(
            [
                "compare",
                str(showcase / "before"),
                str(showcase / "after"),
                "--config",
                str(opt_dir / "config.json"),
                "--recommendation",
                str(opt_dir / "recommended.json"),
                "-o",
                str(cmp_dir),
            ]
        )
        == 0
    )
    compared = json.loads((cmp_dir / "comparison.json").read_text("utf8"))
    assert compared["stable"] is True
    assert compared["unrelated"] == []
    rows = compared["rows"]
    assert len(rows) == 3
    assert rows[0]["actual_gain_pct"] is None
    assert rows[1]["E0_ma"] > 1000 and rows[1]["Er_ma"] < 10
    assert rows[1]["actual_gain_pct"] > 99.0
    assert rows[2]["recalculated_signed_ma"] == pytest.approx(
        -rows[1]["recalculated_signed_ma"], abs=1e-6
    )


@pytest.mark.slow
def test_public_showcase_dual_shunt_crosstalk_end_to_end(tmp_path):
    """校验原创双路共地功率采样示范板的精确清单、跨通道串扰与消耦改板闭环。"""
    showcase = ROOT / "examples/showcase/dual-shunt-crosstalk"
    expected_files = {
        "before/dual-shunt-crosstalk.eprj3",
        "before/pcb/PCB1.epcb2",
        "before/sch/Schematic1/P1.esch2",
        "before/sch/Schematic1/Schematic1.ecfg",
        "after/dual-shunt-crosstalk.eprj3",
        "after/pcb/PCB1.epcb2",
        "after/sch/Schematic1/P1.esch2",
        "after/sch/Schematic1/Schematic1.ecfg",
        "config.json",
        "solve-config.json",
        "README.md",
    }
    actual_files = {
        path.relative_to(showcase).as_posix()
        for path in showcase.rglob("*")
        if path.is_file()
    }
    assert actual_files == expected_files

    uuids = set()
    for variant in ("before", "after"):
        parsed = analyze(showcase / variant)
        assert not [
            d for d in parsed["project"]["diagnostics"] if d.get("level") == "error"
        ]
        assert len(parsed["pcbs"]) == 1
        pcb = parsed["pcbs"][0]
        assert pcb["blocked"] is False
        assert not [d for d in pcb["diagnostics"] if d.get("level") == "error"]
        uuids.add(pcb["uuid"])
    assert len(uuids) == 1

    solve_cfg = json.loads((showcase / "solve-config.json").read_text("utf8"))
    validate_differential(solve_cfg)
    opt_cfg = json.loads((showcase / "config.json").read_text("utf8"))
    assert isinstance(opt_cfg.get("optimization"), dict)
    validate_differential({k: v for k, v in opt_cfg.items() if k != "optimization"})

    solve_dir = tmp_path / "solve-before"
    assert (
        main(
            [
                "solve",
                str(showcase / "before"),
                "--config",
                str(showcase / "solve-config.json"),
                "-o",
                str(solve_dir),
            ]
        )
        == 0
    )
    solved = json.loads((solve_dir / "dc.json").read_text("utf8"))
    assert solved["status"] == "stable"
    assert solved["order"] == ["CH_A", "CH_B"]
    mat_before = solved["levels"][-1]["matrix"]
    assert mat_before[0][1] * 1000 > 50.0 and mat_before[1][0] * 1000 > 50.0

    opt_dir = tmp_path / "opt"
    assert (
        main(
            [
                "optimize",
                str(showcase / "before"),
                "--config",
                str(showcase / "config.json"),
                "-o",
                str(opt_dir),
            ]
        )
        == 0
    )
    cmp_dir = tmp_path / "compare"
    assert (
        main(
            [
                "compare",
                str(showcase / "before"),
                str(showcase / "after"),
                "--config",
                str(opt_dir / "config.json"),
                "--recommendation",
                str(opt_dir / "recommended.json"),
                "-o",
                str(cmp_dir),
            ]
        )
        == 0
    )
    compared = json.loads((cmp_dir / "comparison.json").read_text("utf8"))
    assert compared["stable"] is True
    assert compared["unrelated"] == []
    assert compared["via_changes"] == []
    assert compared["review"] == []
    assert compared["pickup_changes"] == {"CH_A": True, "CH_B": True}

    ch_info = {ch["name"]: ch for ch in compared["groups"][0]["channels"]}
    assert abs(ch_info["CH_A"]["matrix"][2][1]) < 1e-5
    assert abs(ch_info["CH_B"]["matrix"][2][0]) < 1e-5
    assert abs(ch_info["CH_A"]["matrix"][2][1]) < 1e-4 * abs(ch_info["CH_A"]["matrix"][0][1])
    assert abs(ch_info["CH_B"]["matrix"][2][0]) < 1e-4 * abs(ch_info["CH_B"]["matrix"][0][0])

    by_key = {(r["case"], r["channel"]): r for r in compared["rows"]}
    assert len(by_key) == 14
    # 零流跨通道串扰工况：(0, +10 A) -> CH_A，(+10 A, 0) -> CH_B
    zero_a = by_key[(3, "CH_A")]
    zero_b = by_key[(2, "CH_B")]
    for zrow in (zero_a, zero_b):
        assert zrow["actual_a"] == 0.0
        assert zrow["actual_gain_pct"] is None
        assert zrow["E0_ma"] >= 150.0
        assert zrow["Er_ma"] < 0.05
        assert zrow["actual_gain_ma"] / zrow["E0_ma"] > 0.999
    # 单载与同向/反向双载满载工况（两路均核对）
    for case_idx, ch in (
        (2, "CH_A"),
        (3, "CH_B"),
        (6, "CH_A"),
        (6, "CH_B"),
        (7, "CH_A"),
        (7, "CH_B"),
    ):
        full = by_key[(case_idx, ch)]
        assert full["E0_ma"] > 1000.0
        assert full["Er_ma"] < 10.0
        assert full["actual_gain_pct"] > 99.0
