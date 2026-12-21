"""本机同版覆铜复验。只在 CLI 隐藏会话中的完整隔离副本上写入。"""

import argparse
import base64
import io
import json
import math
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import shapely as sh

from kelvinscope.api import _write
from kelvinscope.board import Builder, schematic_index
from kelvinscope.cam import calibrate, compare, drills, gerber
from kelvinscope.connectivity import connect
from kelvinscope.parser import project_entry, read_project
from kelvinscope.proof import (
    EDA_VERSION,
    METHOD,
    digest,
    proof_path,
    proof_times,
    read_proof,
    source_fills,
)
from tools.editor import cli


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


@contextmanager
def session(entry=None):
    busy = {s["sessionId"] for s in cli("session", "list") if s["status"] != "closed"}
    args = ["open", "--headless", "true"]
    if entry:
        args.extend(["--path", entry.as_posix()])
    sid = cli(*args)["sessionId"]
    info = next(s for s in cli("session", "list") if s["sessionId"] == sid)
    require(
        sid not in busy and info["origin"] == "cli" and info["headless"],
        "非本次 CLI 会话",
    )
    try:
        if entry:
            require(Path(info["path"]).resolve() == entry, "目标工程路径不符")
        yield sid
    finally:
        require(
            cli("session", "close", "--session", sid, "--destroy")["status"]
            == "closed",
            "关闭会话失败",
        )


def same(a, b):
    # getSourceStrictComplex 重开后会有浮点往返误差，路径拓扑及操作码必须相同。
    if isinstance(a, dict):
        return (
            isinstance(b, dict)
            and a.keys() == b.keys()
            and all(same(a[k], b[k]) for k in a)
        )
    if isinstance(a, list):
        return (
            isinstance(b, list)
            and len(a) == len(b)
            and all(same(x, y) for x, y in zip(a, b))
        )
    if type(a) in (float, int) and type(b) in (float, int):
        return math.isclose(a, b, rel_tol=0, abs_tol=1e-10)
    return type(a) is type(b) and a == b


def verify_records(expected, records, label):
    lookup = {r["parent"]: {"layer": r["layer"], "fill": r["fill"]} for r in records}
    require(
        len(lookup) == len(records) and lookup.keys() == expected.keys(),
        label + " 的父边界不一致",
    )
    changed = [k for k, v in expected.items() if not same(v, lookup[k])]
    require(
        not changed,
        label + " 与原实铜不一致，需另在工程副本重铺保存并复核 " + str(changed),
    )


def capture(source, project, doc, *, delivery_copy, trace_path):
    trace = {"tool": "tools.verify_pours", "source": str(source), "steps": []}

    def save_trace():
        trace_path.parent.mkdir(parents=True, exist_ok=True)
        trace_path.write_text(
            json.dumps(trace, ensure_ascii=False, allow_nan=False, indent=2),
            encoding="utf8",
        )

    with session() as sid:
        doctor = cli("doctor")
        mode = cli("mode", "query")["mode"]
        loc = cli(
            "invoke",
            "--session",
            sid,
            "--code",
            "return {root:await eda.sys_FileSystem.getProjectsPaths(),client:eda.sys_Environment.isClient(),version:eda.sys_Environment.getEditorCurrentVersion()}",
        )
    require(
        doctor["connected"]
        and doctor["versionMatch"]
        and doctor["bridgeVersion"] == EDA_VERSION
        and mode in {"HALF_OFFLINE", "OFFLINE"},
        "需要本轮 CLI 隐藏会话、匹配的 4.1.126.e878aa07 客户端和本地工程模式",
    )
    require(
        loc["client"] and loc["version"] == doc.head["editVersion"] == "4.1.126",
        "未标定的编辑版本",
    )
    roots = [Path(p).resolve(strict=True) for p in loc["root"]]
    root = next((p for p in roots if p.is_dir()), None)
    require(root is not None and not root.is_relative_to(source), "无法确定隔离工程目录")
    # The unfilled fixture intentionally has no POURED record for one parent.
    expected = source_fills(doc, allow_missing=True)
    parent_ids = {r.id for r in doc.active("POUR")}
    require(parent_ids and expected.keys() <= parent_ids, "覆铜父边界或现有缓存缺失")
    with tempfile.TemporaryDirectory(dir=root, prefix="ks-verify-") as td:
        copy = shutil.copytree(source, Path(td), dirs_exist_ok=True)
        entry = (copy / project["entry"]).resolve()
        for name, h in project["files"].items():
            file = entry if name == project["entry"] else copy / name
            require(sha256(file.read_bytes()).hexdigest() == h, "复制期间输入已改变")

        def run(rebuild):
            args = {
                "uuid": doc.id,
                "ids": sorted(parent_ids),
                "path": entry.as_posix(),
                "rebuild": rebuild,
            }
            with session(entry) as sid:
                def invoke(payload):
                    return cli(
                        "invoke",
                        "--session",
                        sid,
                        "--timeout",
                        "120000",
                        "--args",
                        json.dumps(payload),
                        "--code-file",
                        str(Path(__file__).with_suffix(".js").resolve()),
                        raw=True,
                    )

                outer = invoke(args)
                step_name = "rebuild_and_save" if rebuild else "reopen_drc_cam"
                trace["steps"].append(
                    {"stage": step_name, "session": sid, "cli_outer": outer}
                )
                save_trace()
                if not outer.get("ok"):
                    error = outer.get("error", {})
                    if rebuild or error.get("code") == "REQUEST_TIMEOUT":
                        inspect = invoke({**args, "rebuild": "inspect"})
                        trace["steps"].append(
                            {
                                "stage": "readback_after_failure",
                                "session": sid,
                                "cli_outer": inspect,
                            }
                        )
                        save_trace()
                    else:
                        inspect = None
                    raise ValueError(
                        "CLI/接口复验失败，已先读回当前状态且未重复写入。"
                        f"外层返回={error}，读回={'成功' if inspect and inspect.get('ok') else '未完成'}"
                    )
                result = outer["value"]
                if rebuild and not result.get("rebuilt"):
                    inspect = invoke({**args, "rebuild": "inspect"})
                    trace["steps"].append(
                        {
                            "stage": "readback_after_empty_rebuild",
                            "session": sid,
                            "cli_outer": inspect,
                        }
                    )
                    save_trace()
                    require(
                        inspect.get("ok"),
                        f"重铺结果为空且回读失败，CLI 返回 {inspect.get('error')}",
                    )
                    trace["readback_records"] = len(
                        inspect["value"].get("reloaded", [])
                    )
                    save_trace()
                    raise ValueError(
                        "重铺接口返回 0 个有效覆铜填充。已回读并记录当前状态，"
                        "不会以覆铜边框代替实体铜面，也不会自动重试。"
                    )
                require(result["board"]["uuid"] == doc.id, "回读目标 PCB 不符")
                require(
                    result["board"].get("parentProjectUuid") == result["project"]["uuid"],
                    "PCB 所属工程与当前工程身份不符",
                )
                return result

        print("正在独立副本重铺并核对原缓存", flush=True)
        before = run(True)
        verify_records(expected, before["before"], "编辑器初读")
        require(
            {x["parent"] for x in before["rebuilt"]} == parent_ids,
            "重铺后填充父边界不完整",
        )
        _, saved_docs = read_project(entry)
        saved_fills = source_fills(saved_docs["PCB", doc.id])
        verify_records(saved_fills, before["rebuilt"], "重铺保存后磁盘回读")
        require(saved_fills.keys() == parent_ids, "保存后仍有覆铜填充缺失")
        print("正在重开副本，执行 DRC 并读取制造层", flush=True)
        after = run(False)
        require(
            after["project"]["uuid"] == before["project"]["uuid"],
            "保存重开后工程身份变化",
        )
        verify_records(saved_fills, after["reloaded"], "重开回读")
        require(after["drc"] is True, "副本未通过编辑器 DRC")
        require(
            source_fills(read_project(entry)[1]["PCB", doc.id]) == saved_fills,
            "重开后磁盘缓存已变化",
        )
        payload = base64.b64decode(after["b64"], validate=True)
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            require(z.testzip() is None, "制造数据校验失败")
            files = {k: z.read(k) for k in z.namelist()}
        final_project, final_docs = read_project(entry)
        require(final_docs["PCB", doc.id].id == doc.id, "最终 PCB 身份变化")
        require(
            source_fills(final_docs["PCB", doc.id]) == saved_fills,
            "最终副本的覆铜缓存与保存状态不符",
        )
        delivery_copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(copy, delivery_copy)

    trace.update(
        {
            "client": doctor,
            "mode": mode,
            "runtime": loc,
            "project_roots": [str(p) for p in roots],
            "source_input_sha256": digest(project["files"]),
            "final_input_sha256": digest(final_project["files"]),
            "pcb": doc.id,
            "project_uuid": before["project"]["uuid"],
            "api_results": {
                "rebuild": {
                    "before_records": len(before["before"]),
                    "rebuilt_records": len(before["rebuilt"]),
                    "save": before["save"],
                },
                "reopen": {"records": len(after["reloaded"]), "drc": after["drc"]},
            },
        }
    )
    save_trace()
    return files, final_project, final_docs, {
        "client": EDA_VERSION,
        "project_uuid": before["project"]["uuid"],
        "mode": mode,
        "gerber_sha256": sha256(payload).hexdigest(),
        "rebuilt_sha256": digest(saved_fills),
        "saved_sha256": digest(saved_fills),
        "saved": True,
        "reopened": True,
        "drc": True,
        "workflow_trace_sha256": sha256(trace_path.read_bytes()).hexdigest(),
    }, trace


def check_endpoints(board, layer, holes, rims, drill_ids, matched):
    """按岛核对每个端点。镀孔检查钻后整圈，表贴焊盘取扣孔后内部点。"""
    pads = {
        p["id"]: p["geometry"]
        for p in board["primitives"]
        if p["layer"] == layer and p["type"] == "PAD"
    }
    count = 0
    for link in board["links"]:
        for tap in link["contacts"]:
            if tap["layer"] != layer:
                continue
            rim = rims[drill_ids[link["id"]]]
            require(
                matched[tap["island"]].covers(rim),
                f"第 {layer} 层镀孔 {link['id']} 的制造层铜岛不符",
            )
            count += 1
    for pad in board["pads"]:
        if pad["plated"] or layer not in pad["layers"]:
            continue
        ids = [i for i in pad["islands"] if i in matched]
        probe = pads[pad["id"]].difference(holes).representative_point()
        require(
            len(ids) == 1 and matched[ids[0]].contains(probe),
            f"第 {layer} 层焊盘 {pad['id']} 的制造层铜岛不符",
        )
        count += 1
    return count


def compare_cam(project, docs, doc, files):
    builder = Builder(doc, project, docs, schematic_index(project, docs))
    stack = builder.stack
    names = [
        "Gerber_TopLayer.GTL",
        *[f"Gerber_InnerLayer{i}.G{i}" for i in range(1, len(stack) - 1)],
        "Gerber_BottomLayer.GBL",
    ]
    require(stack[0] == 1 and stack[-1] == 2, "不支持的叠层顺序")
    layers = {}
    texts = {}
    for layer, name in zip(stack, names):
        texts[layer] = text = files[name].decode("utf8")
        require(
            "%MOMM*%" in text and "%FSLAX45Y45*%" in text and "%LPC" not in text,
            "仅支持正片毫米 4:5",
        )
        row = layers[str(layer)] = {"sha256": sha256(files[name]).hexdigest()}
        parents = [r for r in doc.active("POUR") if r.data["layerId"] == layer]
        if parents:
            unit, row["pours"] = calibrate(parents, builder.cache, text)
            builder.verified_units.update({r.id: unit for r in parents})
    print("核对钻孔、各层铜岛和导电区域", flush=True)
    board = connect(builder.build())
    errors = [
        x["code"]
        for x in project["diagnostics"] + board["diagnostics"]
        if x["level"] == "error"
    ]
    require(not errors, f"仍有阻断项 {errors}")
    drill_shapes = []
    plated = []
    for kind in ("PTH", "NPTH"):
        key = f"Drill_{kind}_Through.DRL"
        if key in files:
            shapes = drills(files[key].decode("utf8"))
            drill_shapes.extend(shapes)
            if kind == "PTH":
                plated = shapes
    holes = sh.union_all(drill_shapes)
    require(len(drill_shapes) == len(board["cuts"]), "钻孔数量不符")
    diff = (
        compare(sh.union_all([c["geometry"] for c in board["cuts"]]), holes)
        if holes.area
        else {"xor_ratio": 0.0}
    )
    diff["count"] = len(drill_shapes)
    require(diff["xor_ratio"] < 0.001, "钻孔偏差超限")
    # 钻孔编号由制造文件独立确定。逐孔核对真实镀接层，不能只比较面积总量。
    tree = sh.STRtree(plated)
    expected = {}
    for item in board["pads"] + board["vias"]:
        if item["plated"]:
            ids = tree.query(item["drill"].centroid, predicate="within")
            require(len(ids) == 1, "镀通孔不能唯一对应独立钻孔数据")
            expected[item["id"]] = int(ids[0])
    require(
        len(expected)
        == len(set(expected.values()))
        == len(plated)
        == len(board["links"]),
        "镀通孔与跨层连接数量或位置不符",
    )
    rims = [p.boundary for p in plated]
    for layer, text in texts.items():
        original = gerber(text)
        cam = original.difference(holes)
        sh.prepare(original)
        contacts = {expected[x["id"]] for x in board["links"] if layer in x["layers"]}
        if rims:
            full = {i for i, v in enumerate(sh.covers(original, rims)) if v}
            touched = {i for i, v in enumerate(sh.intersects(original, rims)) if v}
            require(contacts == full == touched, f"第 {layer} 层的孔壁接触不符或不完整")
        islands = {
            i["id"]: i["geometry"] for i in board["islands"] if i["layer"] == layer
        }
        require(cam.area > 0 and islands, "空铜层无法验证")
        parts = sh.get_parts(cam)
        sh.prepare(parts)
        tree = sh.STRtree(parts)
        mapped = set()
        matched = {}
        for idx, island in islands.items():
            ids = tree.query(island.representative_point(), predicate="within")
            require(
                len(ids) == 1 and int(ids[0]) not in mapped, "制造层铜岛无法一一对应"
            )
            j = int(ids[0])
            require(
                island.contains(parts[j].representative_point()), "制造层铜岛反查失败"
            )
            mapped.add(j)
            matched[idx] = parts[j]
        row = layers[str(layer)]
        row["plated_contacts"] = len(contacts)
        row["endpoint_contacts"] = check_endpoints(
            board, layer, holes, rims, expected, matched
        )
        row.update(
            regions=len(islands),
            cam_regions=len(parts),
            unmatched=len(parts) - len(mapped),
            metal=compare(sh.union_all(list(islands.values())), cam),
        )
        require(
            row["unmatched"] == 0 and row["metal"]["xor_ratio"] < 0.001,
            "制造层铜岛或面积差异超限",
        )
        print(layer, len(islands), row["metal"]["xor_ratio"], flush=True)
    return {
        "drills": diff,
        "endpoints": len(board["pads"]) + len(board["vias"]),
        "layers": layers,
        "units": builder.verified_units,
        "stack": stack,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--pcb", help="多板工程中按 PCB UUID 或名称选择目标板")
    parser.add_argument(
        "--copy-to", type=Path, required=True, help="新建完整隔离工程副本目录"
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="新建的复验 JSON 文件"
    )
    parser.add_argument(
        "--cache", action="store_true", help="按输入摘要缓存到当前用户本机"
    )
    args = parser.parse_args()
    entry = project_entry(args.source).resolve()
    require(entry.suffix.lower() == ".eprj3", "重铺复验只支持 .eprj3 文件夹工程")
    root = entry.parent
    delivery_copy = args.copy_to.resolve()
    target = args.output.resolve()
    require(
        not target.is_relative_to(root)
        and not delivery_copy.is_relative_to(root)
        and not root.is_relative_to(delivery_copy)
        and not delivery_copy.exists()
        and target.suffix == ".json"
        and not target.exists(),
        "请在输入目录之外指定全新的隔离副本和 .json 文件",
    )
    require(__debug__, "制造层解码必须启用断言")
    project, docs = read_project(args.source)
    boards = [d for d in docs.values() if d.type == "PCB"]
    matches = (
        [d for d in boards if args.pcb in (d.id, d.one("META").get("title"))]
        if args.pcb
        else boards
    )
    require(len(matches) == 1, "请为多板工程指定唯一的 PCB UUID 或名称")
    doc = matches[0]
    trace_path = target.with_suffix(".cli.json")
    cam_path = target.with_name(target.stem + "-manufacturing.zip")
    require(
        not trace_path.exists() and not cam_path.exists(),
        "复验日志或制造层产物已存在，请指定新输出名称",
    )
    try:
        files, final_project, final_docs, editor, _trace = capture(
            root,
            project,
            doc,
            delivery_copy=delivery_copy,
            trace_path=trace_path,
        )
    except Exception as exc:
        delivery_copy.parent.mkdir(parents=True, exist_ok=True)
        if not delivery_copy.exists():
            shutil.copytree(root, delivery_copy)
        failure_path = target.with_name(target.stem + "-failure.json")
        failure_path.write_text(
            json.dumps(
                {
                    "status": "BLOCKED",
                    "source_input_sha256": digest(project["files"]),
                    "pcb": doc.id,
                    "eda_version": EDA_VERSION,
                    "error": f"{type(exc).__name__}: {exc}",
                    "proof_generated": False,
                    "cli_trace": trace_path.name if trace_path.exists() else None,
                    "delivered_copy_status": "unmodified_source_copy",
                },
                ensure_ascii=False,
                allow_nan=False,
                indent=2,
            ),
            encoding="utf8",
        )
        raise
    with zipfile.ZipFile(cam_path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    issued, expires = proof_times()
    proof = dict(
        method=METHOD,
        input_sha256=digest(final_project["files"]),
        source_input_sha256=digest(project["files"]),
        pcb=doc.id,
        edit_version=final_docs["PCB", doc.id].head["editVersion"],
        eda_version=EDA_VERSION,
        created_at_utc=issued,
        expires_at_utc=expires,
        manufacturing_archive=cam_path.name,
        manufacturing_archive_sha256=sha256(cam_path.read_bytes()).hexdigest(),
        **editor,
        **compare_cam(final_project, final_docs, final_docs["PCB", doc.id], files),
    )
    proof["checksum"] = digest(proof)
    require(
        read_project(args.source)[0]["files"] == project["files"],
        "复验期间原工程发生变化",
    )
    text = json.dumps(proof, ensure_ascii=False, allow_nan=False, indent=2)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf8", newline="\n") as f:
        f.write(text)
    read_proof(final_project, final_docs["PCB", doc.id], proof["stack"], target)
    print(target)
    if args.cache:
        local = proof_path(project, doc.id)
        require(not local.resolve().is_relative_to(root), "缓存目录不能位于输入内")
        local.parent.mkdir(parents=True, exist_ok=True)
        _write(local, text)
        print(local)


if __name__ == "__main__":
    main()
