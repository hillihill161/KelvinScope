"""用内存中的官方导出结构检查 .eprj2 接口，无需启动编辑器。"""

import base64
import io
import json
import subprocess
import zipfile
from hashlib import sha256
from pathlib import Path

import pytest
import shapely as sh
from conftest import fill, head, line, pad, record, shunt

from kelvinscope import legacy
from kelvinscope.api import analyze
from kelvinscope.cam import drills
from kelvinscope.cli import main
from kelvinscope.geometry import MIL, pad_shape
from kelvinscope.legacy_cam import (
    board_copper,
    check_rebuild,
    match_drills,
    match_islands,
)
from kelvinscope.parser import read_project


def payload(rows, count=1):
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, "w") as file:
        file.writestr("project2.json", "{}")
        for i in range(count):
            file.writestr(f"data{i}.epru", "|\n".join(rows).encode())
    return base64.b64encode(memory.getvalue()).decode()


def editor(uid="p", **changes):
    return {
        "uuid": uid,
        "components": [],
        "pins": [],
        "drc": True,
        "errors": [],
        "pours": [],
        "poured": 0,
        **changes,
    }


@pytest.fixture
def source(tmp_path):
    f = tmp_path / "旧 工程.EPRJ2"
    f.write_bytes(b"SQLite format 3\x00fixture")
    return f


@pytest.fixture
def bridge(monkeypatch, source):
    """实际执行复制、会话保护、导出解码、解析及清理，仅替换 CLI 进程。"""
    state = {
        "data": {
            "payload": payload([head(), line()]),
            "version": "4.1.126",
            "boards": [editor()],
            "schematics": [],
            "pages": [],
        },
        "sessions": [{"sessionId": "busy", "status": "ready", "origin": "user"}],
        "calls": [],
    }

    def run(command, **options):
        exe, action, *args = command
        assert exe == "test-editor"
        state["calls"].append(action)
        assert "shell" not in options and options["timeout"] > 0
        if action == "doctor":
            value = {
                "connected": True,
                "versionMatch": True,
                "bridgeVersion": "4.1.126.mock",
                **state.get("doctor", {}),
            }
        elif action == "mode":
            value = {"mode": state.get("mode", "HALF_OFFLINE")}
        elif action == "session" and args == ["list"]:
            value = state["sessions"]
        elif action == "open":
            f = state["copy"] = Path(args[1])
            assert args == ["--path", f.as_posix(), "--headless", "true"]
            assert f != source and f.read_bytes() == source.read_bytes()
            value = {
                "sessionId": "fresh",
                "path": str(f),
                "status": "ready",
                "origin": "cli",
                "headless": True,
                **state.get("session", {}),
            }
            state["sessions"].append(value)
            if state.get("timeout"):
                raise subprocess.TimeoutExpired(command, 40)
        elif action == "session" and args == [
            "close",
            "--session",
            "fresh",
            "--destroy",
        ]:
            value = state["sessions"][-1]
            value["status"] = "closed"
        elif action == "invoke":
            assert args[:2] == ["--session", "fresh"]
            assert Path(args[args.index("--code-file") + 1]).is_file()
            assert (
                json.loads(args[args.index("--args") + 1])["path"]
                == state["copy"].as_posix()
            )
            if state.get("change"):
                source.write_bytes(source.read_bytes() + b"changed")
            value = state["data"]
            if Path(args[args.index("--code-file") + 1]).name == "legacy_verify.js":
                assert json.loads(args[args.index("--args") + 1])["uuid"] == "p"
                value = state["evidence"]
            if state.get("broken"):
                return subprocess.CompletedProcess(
                    command, 0, b'{"ok":false,"error":{"message":"export failed"}}'
                )
        else:
            pytest.fail(str(command))
        return subprocess.CompletedProcess(
            command, 0, json.dumps({"ok": True, "value": value}).encode()
        )

    monkeypatch.setattr(legacy, "executable", lambda: "test-editor")
    monkeypatch.setattr(legacy.subprocess, "run", run)
    return state


def test_export_tree_preserves_scope_and_origin(source, bridge):
    rows = [
        head("BOARD", "brd"),
        record("META", "META", {"title": "board"}),
        head("SCH", "sch"),
        record("META", "META", {"board": "brd"}),
        head("SCH_PAGE", "page"),
        record("META", "META", {"schematic": "sch"}),
        head(),
        record("META", "META", {"title": "同名", "board": "brd"}),
        line(),
        head(u="q"),
        record("META", "META", {"title": "同名"}),
        pad("alt"),
    ]
    bridge["data"].update(
        payload=payload(rows),
        boards=[editor(), editor("q")],
        schematics=["sch"],
        pages=[{"uuid": "page", "schematic": "sch"}],
    )
    old = source.read_bytes()
    data = analyze(source.parent)
    project = data["project"]
    assert project["format"] == "eprj2" and project["entry"] == source.name
    assert project["files"] == {source.name: sha256(old).hexdigest()}
    assert (
        project["conversion"]["sha256"] == sha256("|\n".join(rows).encode()).hexdigest()
    )
    assert project["pages"][0]["board"] == "brd"
    assert [b["board"] for b in data["pcbs"]] == ["brd", ""]
    assert data["pcbs"][0]["primitives"][0]["source"]["line"] == 9
    assert source.read_bytes() == old and not bridge["copy"].exists()
    assert [s["status"] for s in bridge["sessions"]] == ["ready", "closed"]
    with pytest.raises(ValueError, match="UUID"):
        analyze(source, pcb="同名")
    assert analyze(source, pcb="q")["pcbs"][0]["pads"][0]["num"] == "alt"


@pytest.mark.parametrize(
    "cmd", ["inspect", "validate", "parse", "render", "list-nets", "list-components"]
)
def test_cli_legacy_commands(cmd, bridge, source, capsys):
    dest = source.parent / "report"
    args = [cmd, str(source)]
    if cmd in {"parse", "render"}:
        args.extend(["-o", str(dest)])
    assert main(args) == 0
    assert "EDA 副本读取" in capsys.readouterr().out
    assert (dest / "index.html").is_file() == (cmd == "render")
    if dest.exists():
        assert json.loads((dest / "project.json").read_bytes())["pcbs"][0]["editor"][
            "drc"
        ]


@pytest.mark.parametrize("problem", ["net", "missing", "ok"])
def test_footprint_pin_reconciliation(bridge, source, problem):
    pins = [
        {"id": "ca", "component": "c", "num": "1", "net": "BUS", "xy_mil": [110, 10]},
        {"id": "cb", "component": "c", "num": "2", "net": "GND", "xy_mil": [190, 10]},
    ]
    if problem == "net":
        pins[1]["net"] = "OTHER"
    if problem == "missing":
        pins.append(dict(pins[1], id="cc", num="3"))
    bridge["data"].update(
        payload=payload(shunt()), boards=[editor(components=["c"], pins=pins)]
    )
    b = analyze(source)["pcbs"][0]
    assert b["blocked"] == (problem != "ok")
    assert b["editor"]["unmodeled"] == (["cc"] if problem == "missing" else [])
    assert len(b["pads"]) == 2 and b["shunts"][0]["ref"] == "RS8"


@pytest.mark.parametrize(
    "fault",
    [
        "broken",
        "timeout",
        "change",
        "empty",
        "bad-archive",
        "duplicate",
        "identity",
        "drc-type",
        "invalid-pin",
    ],
)
def test_import_failure_never_reuses_or_leaks_session(bridge, source, fault):
    data = bridge["data"]
    bridge[fault] = True
    if fault == "empty":
        data["payload"] = ""
    if fault == "bad-archive":
        data["payload"] = "QUJD"
    if fault == "duplicate":
        data["payload"] = payload([head()], 2)
    if fault == "identity":
        data["boards"] = [editor("other")]
    if fault == "drc-type":
        data["boards"][0]["drc"] = "true"
    if fault == "invalid-pin":
        data["boards"][0]["pins"] = [{}]
    with pytest.raises(ValueError):
        read_project(source)
    assert bridge["calls"].count("open") == 1
    assert [s["status"] for s in bridge["sessions"]] == ["ready", "closed"]
    assert not bridge["copy"].exists()


@pytest.mark.parametrize(
    "change",
    [
        {"sessionId": "busy"},
        {"headless": False},
        {"origin": "user"},
        {"path": "elsewhere"},
    ],
)
def test_only_owned_session(bridge, source, change):
    bridge["session"] = change
    assert main(["inspect", str(source)]) == 2
    assert "invoke" not in bridge["calls"] and all(
        s["status"] == "ready" for s in bridge["sessions"]
    )


@pytest.mark.parametrize(
    "change",
    [
        {"mode": "ONLINE"},
        {"doctor": {"connected": False}},
        {"doctor": {"versionMatch": False}},
    ],
)
def test_unavailable_or_online(bridge, source, change):
    bridge.update(change)
    assert main(["render", str(source), "-o", str(source.parent / "out")]) == 2
    assert "open" not in bridge["calls"] and not (source.parent / "out").exists()


def test_missing_client_and_offline_folder(monkeypatch, source, factory):
    monkeypatch.setenv("KELVINSCOPE_EDA_CLI", str(source.parent / "missing"))
    with pytest.raises(ValueError, match="CLI"):
        analyze(source)
    assert not analyze(factory([head(), line()]))["pcbs"][0]["blocked"]


def test_preflight_before_launch(bridge, source):
    (source.parent / "other.eprj3").write_text("{}")
    assert main(["inspect", str(source.parent)]) == 2
    assert main(["render", str(source), "-o", str(source)]) == 2
    journal = source.with_name(source.name + "-wal")
    journal.write_bytes(b"change")
    assert main(["validate", str(source)]) == 2
    journal.write_bytes(b"")
    source.write_text("bad")
    assert main(["inspect", str(source)]) == 2
    assert bridge["calls"] == []


def test_legacy_rejects_wrong_proof(bridge, source):
    board = analyze(source, pour_proof="other.json")["pcbs"][0]
    assert board["blocked"] and any(
        d["code"] == "BAD_POUR_PROOF" for d in board["diagnostics"]
    )


@pytest.mark.parametrize("passed", [True, False])
def test_solver_uses_snapshot_and_obeys_drc(bridge, source, passed):
    settings = json.loads(
        (Path(__file__).parents[2] / "examples/dc/bar.json").read_bytes()
    )
    settings.update(pcb="p")
    shape = {"padType": "RECT", "width": 20, "height": 100}
    rows = [
        head(),
        record("BOARD", "BOARD", {"path": [["R", -100, 200, 800, 400, 0, 0]]}),
        pad("IN", -10, 0, n="RET", defaultPad=shape),
        pad("OUT", 410, 0, n="RET", defaultPad=shape),
        fill("plane", [["R", 0, 50, 400, 100, 0, 0]], net="RET"),
    ]
    bridge["data"].update(
        payload=payload(rows),
        boards=[
            editor(
                drc=passed,
                errors=[] if passed else [{"name": "Netlist Error", "count": 1}],
            )
        ],
    )
    config = source.parent / "cfg.json"
    config.write_text(json.dumps(settings))
    out = source.parent / "solve"
    assert main(["solve", str(source), "--config", str(config), "-o", str(out)]) == int(
        not passed
    )
    result = json.loads((out / "dc.json").read_bytes())
    if passed:
        assert result["levels"][-1]["r_ohm"] == pytest.approx(0.002)
        assert result["input"]["conversion"]["editor"] == "4.1.126"
    else:
        assert (
            result["error"]["code"] == "BLOCKED"
            and "EDITOR_DRC" in result["error"]["message"]
        )
        assert "levels" not in result


def old_head():
    return head().replace("4.1.126", "3.2.91")


@pytest.mark.parametrize("version", ["3.2.91", "3.2.121", "4.1.126"])
def test_converted_pad_units_are_bound_to_verified_revision(factory, version):
    rounded = pad("land", defaultPad={"padType": "RECT", "width": 20,
                                      "height": 36, "radius": 50})
    drill = pad("hole", x=100, n="", layer=12, plated=True,
                padOffsetX=0, padOffsetY=0,
                hole={"holeType": "ROUND", "width": 10, "height": 10},
                defaultPad={"padType": "ELLIPSE", "width": 10, "height": 10})
    b = analyze(factory([head().replace("4.1.126", version), rounded, drill]))["pcbs"][0]
    if version == "3.2.91":
        assert len(b["pads"]) == 2 and len(b["cuts"]) == 1
        assert b["pads"][1]["drill_only"]
        land, = [p for p in b["primitives"] if p["type"] == "PAD"]
        assert land["geometry"].area / MIL**2 == pytest.approx(720 - (4 - 3.14159265)*25, abs=.02)
        assert "legacy_cam" not in b
    else:
        assert b["blocked"] and not b["pads"]


def test_relative_pad_radius_keeps_modern_units():
    spec = {"padType": "RECT", "width": 20, "height": 36, "radius": 9}
    original = pad_shape(spec, relative_radius=True)
    modern = pad_shape(spec)
    assert original.area > modern.area
    assert original.area / MIL**2 == pytest.approx(
        720 - (4 - 3.14159265) * 0.9**2, abs=0.001
    )
    with pytest.raises(ValueError):
        pad_shape(dict(spec, radius=101), relative_radius=True)
    with pytest.raises(ValueError):
        pad_shape(dict(spec, radius=17))


@pytest.mark.parametrize(
    "mode", ["clear", "touch", "named", "offset", "modern", "undersized"]
)
def test_empty_annulus_never_adds_copper(bridge, source, mode):
    p = pad(
        "mechanical",
        n="N" if mode == "named" else "",
        layer=12,
        plated=True,
        padOffsetX=1 if mode == "offset" else 0,
        padOffsetY=0,
        hole={"holeType": "ROUND", "width": 10, "height": 10},
        defaultPad={
            "padType": "ELLIPSE",
            "width": 9 if mode == "undersized" else 10,
            "height": 10,
        },
    )
    rows = [head() if mode == "modern" else old_head(), p]
    if mode == "touch":
        rows.append(fill("plane", [["R", -15, 15, 30, 30, 0, 0]]))
    bridge["data"]["payload"] = payload(rows)
    board = analyze(source)["pcbs"][0]
    assert not board["links"] and not any(
        x["type"] == "PAD" for x in board["primitives"]
    )
    assert board["blocked"] == (mode != "clear")
    if mode in {"clear", "touch"}:
        assert len(board["cuts"]) == 1 and board["pads"][0]["drill_only"]
        assert board["pads"][0]["layers"] == []
        if mode == "touch":
            assert any(x["code"] == "NET_CONTACT" for x in board["diagnostics"])
    else:
        assert any(x["code"] == "BAD_PRIMITIVE" for x in board["diagnostics"])


@pytest.mark.parametrize("net", ["N", "OTHER"])
def test_short_line_only_in_same_net_hole(factory, net):
    v = record(
        "VIA",
        "v",
        {
            "netName": "N",
            "viaType": "NORMAL",
            "centerX": 0,
            "centerY": 0,
            "holeDiameter": 14,
            "viaDiameter": 24,
        },
    )
    b = analyze(factory([head(), v, line(net=net, end=(1, 0))]))["pcbs"][0]
    assert b["blocked"] == (net != "N")
    assert any(
        d["code"] == ("DRILLED_TRACK" if net == "N" else "NO_METAL")
        for d in b["diagnostics"]
    )


def copper_file(size=2.54):
    return (
        "G04 sample*\n%FSLAX45Y45*%\n%MOMM*%\n"
        f"%ADD10R,{size}X{size}*%\nG04 Copper Start*\nD10*\n"
        "X127000Y127000D03*\nG04 Copper End*\nM02*"
    )


def legacy_plane(bridge, fault):
    fills = [
        {
            "fill": True,
            "strokeWidth": 0,
            "path": [[2, 2, "L", 98, 2, 98, 98, 2, 98, 2, 2]],
        }
    ]
    rows = [
        old_head(),
        record("BOARD", "BOARD", {"path": [["R", -50, 150, 200, 200, 0, 0]]}),
        fill("bottom", [["R", 0, 100, 100, 100, 0, 0]], 2, "N"),
        record(
            "POUR",
            "edge",
            {
                "netName": "N",
                "layerId": 1,
                "path": [["R", -2, 102, 104, 104, 0, 0]],
                "pourType": {"pourType": "SOLID", "fineness": 4},
            },
            3,
        ),
        record(
            "POURED",
            ["POURED", "edge"],
            {"pourFill": fills, "invalid": fault == "invalid"},
            2 if fault == "early" else 4,
        ),
    ]
    bridge["data"].update(
        payload=payload(rows),
        boards=[editor(pours=["edge"], poured=1, drc=fault != "drc")],
    )
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, "w") as z:
        z.writestr("Gerber_TopLayer.GTL", copper_file(1 if fault == "cam" else 2.54))
        if fault != "missing":
            z.writestr(
                "Gerber_BottomLayer.GBL", copper_file(2 if fault == "bottom" else 2.54)
            )
    if fault == "stale":
        fills[0]["path"][0][3] = 80
    bridge["evidence"] = {
        "uuid": "wrong" if fault == "board" else "p",
        "source": "|\n".join(rows),
        "cam": base64.b64encode(memory.getvalue()).decode(),
        "rebuilt": [
            {
                "parent": "wrong" if fault == "parent" else "edge",
                "layer": 1,
                "fill": fills,
            }
        ],
    }


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "drc",
        "invalid",
        "early",
        "cam",
        "bottom",
        "missing",
        "stale",
        "board",
        "parent",
        "no-library",
    ],
)
def test_legacy_plane_guards(bridge, source, monkeypatch, fault):
    legacy_plane(bridge, fault)
    if fault == "no-library":
        monkeypatch.setattr(legacy, "find_spec", lambda name: None)
    b = analyze(source)["pcbs"][0]
    assert b["blocked"] == (fault != "ok"), b["diagnostics"]
    if fault in ("ok", "drc"):
        assert b["legacy_cam"]["matched"] and b["legacy_cam"]["units"] == {"edge": 1}
        assert b["pour_checks"][0]["accepted"]
        assert b["edit_version"] == "3.2.91"
    else:
        if fault == "bottom":
            assert not b["legacy_cam"]["matched"]
            assert any(d["code"] == "LEGACY_CAM" for d in b["diagnostics"])
            assert not any(i["layer"] == 1 for i in b["islands"])
        assert not b["pour_checks"][0]["accepted"]
        assert not any(p["type"] == "POURED" for p in b["primitives"])
    assert bridge["sessions"][-1]["status"] == "closed"


def test_cam_checks_local_changes_and_holes():
    square = sh.box(0, 0, 100, 100)
    with pytest.raises(ValueError, match="避让孔"):
        check_rebuild(square, square.difference(sh.box(2, 2, 2.001, 2.001)))
    with pytest.raises(ValueError, match="差异超限"):
        check_rebuild(square, square.difference(sh.box(0, 0, 0.01, 0.01)))
    with pytest.raises(ValueError, match="一一对应"):
        match_islands({0: square}, sh.box(200, 200, 300, 300))
    with pytest.raises(ValueError, match="数量不符"):
        match_islands({0: square}, sh.union_all([square, sh.box(110, 110, 120, 120)]))


def test_drilling_checks_each_hole_even_when_total_area_matches():
    data = "METRIC,LZ,0000.00000\nT01C4.0\nT02C0.2\nT01\nX0.0Y0.0\nT02\nX5.0Y0.0"
    large, small = drills(data)
    board = {
        "cuts": [{"id": "a", "geometry": large}, {"id": "b", "geometry": small}],
        "pads": [{"id": "a", "plated": True}, {"id": "b", "plated": True}],
        "vias": [],
    }
    assert match_drills(board, {"PTH": data})[2] == {"a": 0, "b": 1}
    with pytest.raises(ValueError, match="单孔几何差异超限 b"):
        match_drills(board, {"PTH": data.replace("C0.2", "C0.21")})
    with pytest.raises(ValueError, match="镀孔类型"):
        match_drills(board, {"NPTH": data})


@pytest.mark.parametrize(
    "invalid", ["X0.0Y0.0", "T02\nX0.0Y0.0", "T01\nX0.0Y0.0G85", "T01\nG91"]
)
def test_drill_file_rejects_unsupported_or_incomplete_rows(invalid):
    with pytest.raises(ValueError):
        drills("METRIC,LZ,0000.00000\nT01C0.2\n" + invalid)


def test_plotted_text_must_be_wholly_outside():
    area = (
        "G04 Text Start*\nG36*\nX300000Y300000D02*\nX400000Y300000D01*\n"
        "X400000Y400000D01*\nX300000Y300000D01*\nG37*\nG04 Text End*\nM02*"
    )
    text = copper_file().replace("M02*", area)
    assert board_copper(text, sh.box(0, 0, 2.8, 2.8))[1]
    with pytest.raises(ValueError, match="文字"):
        board_copper(text, sh.box(0, 0, 3.1, 3.1))


def layer(i, kind="CUSTOM"):
    return record("LAYER", ["LAYER", i], {"layerId": i, "layerType": kind, "use": True})


def mapped_footprint(mapping, net=""):
    return [
        head("FOOTPRINT", "fp"),
        record("LAYER", ["LAYER", 87], {"layerType": "CUSTOM"}),
        fill("graphics", [["R", 0, 10, 20, 10, 0, 0]], 87, net),
        pad("a", n="", num="1", x=10, y=5),
        head(),
        layer(71),
        layer(72),
        record(
            "COMPONENT",
            "first",
            {
                "x": 10,
                "y": 20,
                "angle": 0,
                "layerId": 2,
                "attrs": {"Footprint": "fp", "Designator": "U1"},
                "layerIdReplacements": mapping,
            },
        ),
        record("PAD_NET", ["PAD_NET", "first", "1", "a"], {"padNet": "A"}),
    ]


def test_custom_layers_resolve_per_instance_without_changing_copper(factory):
    rows = mapped_footprint({"87": 71})
    for i, mapping in enumerate([{"87": 72}, {}]):
        cid = f"other{i}"
        rows += [
            record(
                "COMPONENT",
                cid,
                {
                    "x": 100 + 50 * i,
                    "y": 20,
                    "angle": 0,
                    "layerId": 1,
                    "attrs": {"Footprint": "fp", "Designator": cid},
                    "layerIdReplacements": mapping,
                },
            ),
            record("PAD_NET", ["PAD_NET", cid, "1", "a"], {"padNet": cid}),
        ]
    b = analyze(factory(rows))["pcbs"][0]
    assert not b["blocked"], b["diagnostics"]
    assert [(r["origin"], r["layer"]) for r in b["footprint_auxiliary"]] == [
        (87, 71),
        (87, 72),
        (87, 87),
    ]
    assert [(p["layers"], p["net"]) for p in b["pads"]] == [
        ([2], "A"),
        ([1], "other0"),
        ([1], "other1"),
    ]
    assert b["pads"][0]["center_mm"] == pytest.approx([20 * MIL, 15 * MIL])
    assert [p["type"] for p in b["primitives"]] == ["PAD"] * 3


@pytest.mark.parametrize(
    "mapping",
    [{"1": 71}, {"87": 1}, {"87": 73}, {"88": 72}, {"87": True}, {"087": 71}, [71]],
)
def test_uncertain_layer_map_blocks_instance(factory, mapping):
    b = analyze(factory(mapped_footprint(mapping)))["pcbs"][0]
    assert b["blocked"] and not b["pads"]
    assert any("封装层替换" in d["message"] for d in b["diagnostics"])


@pytest.mark.parametrize("bad", ["net", "mapping", "copper", "conflict"])
def test_custom_layer_cannot_mask_electrical_geometry(factory, bad):
    rows = mapped_footprint({"87": 71}, "N" if bad == "net" else "")
    if bad == "mapping":
        rows.append(
            record(
                "FOOTPRINT_NET", ["FOOTPRINT_NET", "first", "graphics"], {"net": "N"}
            )
        )
    if bad == "copper":
        rows[5] = layer(71, "SIGNAL")
    if bad == "conflict":
        rows[1] = record("LAYER", ["LAYER", 87], {"layerId": 75, "layerType": "CUSTOM"})
    b = analyze(factory(rows))["pcbs"][0]
    assert b["blocked"] and any(d["code"] == "BAD_PRIMITIVE" for d in b["diagnostics"])


@pytest.mark.parametrize(
    "fault", ["ok", "layer", "net", "center", "offset", "special", "wall"]
)
def test_modern_component_drill_only_requires_pin_match(bridge, source, fault):
    rows = mapped_footprint({"87": 71})
    rows[3] = pad(
        "a",
        n="",
        num="1",
        layer=12,
        plated=True,
        padOffsetX=1 if fault == "offset" else 0,
        padOffsetY=0,
        hole={"holeType": "ROUND", "width": 10, "height": 10},
        defaultPad={"padType": "ELLIPSE", "width": 10, "height": 10},
        specialPad=[
            {
                "startLayer": 1,
                "endLayer": 1,
                "pad": {"padType": "ELLIPSE", "width": 14, "height": 14},
            }
        ]
        if fault == "special"
        else [],
    )
    rows[-1] = record("PAD_NET", ["PAD_NET", "first", "1", "a"], {"padNet": ""})
    if fault == "wall":
        rows.append(fill("exposed", [["R", -20, 40, 60, 60, 0, 0]]))
    pin = {
        "component": "first",
        "id": "firsta",
        "num": "1",
        "net": "N" if fault == "net" else "",
        "layer": 1 if fault == "layer" else 12,
        "xy_mil": [12 if fault == "center" else 10, 20],
    }
    bridge["data"].update(
        payload=payload(rows), boards=[editor(components=["first"], pins=[pin])]
    )
    b = analyze(source)["pcbs"][0]
    assert b["blocked"] == (fault != "ok"), b["diagnostics"]
    assert not b["links"] and not any(p["type"] == "PAD" for p in b["primitives"])
    if fault in ("ok", "wall"):
        assert b["pads"][0]["drill_only"] and b["cuts"][0]["layers"] == [1, 2]
        assert not b["editor"]["unmodeled"]
        assert any(d["code"] == "NET_CONTACT" for d in b["diagnostics"]) == (
            fault == "wall"
        )
    else:
        assert not b["pads"] and b["editor"]["unmodeled"] == ["firsta"]


def set_plane_version(bridge, version):
    evidence = bridge["evidence"]
    evidence["source"] = evidence["source"].replace("3.2.91", version)
    bridge["data"]["payload"] = payload(evidence["source"].split("|\n"))


@pytest.mark.parametrize(
    "version", ["3.2.91", "3.2.121", "3.2.149.88089769", "3.2.212", "4.1.126"]
)
def test_early_pour_needs_rebuild_and_two_manufacturing_checks(bridge, source, version):
    legacy_plane(bridge, "early")
    set_plane_version(bridge, version)
    bridge["evidence"]["after"] = bridge["evidence"]["cam"]
    b = analyze(source)["pcbs"][0]
    assert not b["blocked"], b["diagnostics"]
    assert b["legacy_cam"]["matched"] and b["legacy_cam"]["early"] == ["edge"]
    assert b["legacy_cam"]["rebuilt"]["layers"]["1"]["islands"] == 1
    assert b["pour_checks"][0]["early"] and b["pour_checks"][0]["accepted"]


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "unit",
        "bottom",
        "bad-source",
        "invalid",
        "stale",
        "no-parent",
        "duplicate",
        "wrong-count",
        "missing-layer",
    ],
)
def test_modern_plane_rejects_inconsistent_evidence_without_fallback(
    bridge, source, fault
):
    legacy_plane(
        bridge, "bottom" if fault == "bottom" else "cam" if fault == "unit" else "early"
    )
    second = bridge["evidence"]["cam"]
    legacy_plane(bridge, fault if fault in ("invalid", "stale") else "early")
    set_plane_version(bridge, "4.1.126")
    e = bridge["evidence"]
    if fault != "missing":
        e["after"] = second
    if fault == "bad-source":
        e["source"] = e["source"].replace('"netName": "N"', '"netName": "M"')
    if fault == "no-parent":
        e["rebuilt"][0].pop("parent")
    if fault == "duplicate":
        e["rebuilt"] *= 2
    if fault == "wrong-count":
        bridge["data"]["boards"][0]["poured"] = 2
    if fault == "missing-layer":
        e["rebuilt"][0]["layer"] = 2
    b = analyze(source)["pcbs"][0]
    assert b["blocked"] and not b["pour_checks"][0]["accepted"]
    assert not any(p["type"] == "POURED" for p in b["primitives"])
    assert not any(i["layer"] == 1 for i in b["islands"])


def test_empty_cache_never_borrows_rebuilt_copper(bridge, source):
    legacy_plane(bridge, "ok")
    e = bridge["evidence"]
    empty = record(
        "POUR",
        "empty",
        {
            "netName": "Z",
            "layerId": 1,
            "path": [["R", 0, 60, 40, 40, 0, 0]],
            "pourType": {"pourType": "SOLID", "fineness": 4},
        },
    )
    e["source"] += "|\n" + empty
    bridge["data"]["boards"][0]["pours"].append("empty")
    rows = e["source"].split("|\n") + [
        record("POURED", ["POURED", "empty"], {"pourFill": []}, 4)
    ]
    bridge["data"]["payload"] = payload(rows)
    b = analyze(source)["pcbs"][0]
    assert b["blocked"] and any(d["code"] == "NO_POURED" for d in b["diagnostics"])
    assert [p["parent"] for p in b["pour_checks"] if p["accepted"]] == ["edge"]
    e["rebuilt"].append(dict(e["rebuilt"][0], parent="empty"))
    b = analyze(source)["pcbs"][0]
    assert b["blocked"] and not any(p["accepted"] for p in b["pour_checks"])
