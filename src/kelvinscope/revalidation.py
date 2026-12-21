"""同版覆铜复验核心。

所有写入、保存、重开、DRC 和制造层导出都只针对新建的隔离副本。该模块
故意不依赖 ``tools``，因此安装 wheel 后桌面端仍能安全探测和调度复验。
"""

import argparse
import base64
import io
import json
import math
import os
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from hashlib import file_digest, sha256
from pathlib import Path

import shapely as sh

from .api import _write
from .board import Builder, schematic_index
from .cam import calibrate, compare, drills, gerber
from .connectivity import connect
from .eda_cli import cli, find_cli
from .parser import project_entry, read_project
from .proof import (
    EDA_VERSION,
    METHOD,
    digest,
    proof_path,
    proof_times,
    read_proof,
    source_fills,
)


def probe_eda_revalidation(cli_func=None):
    """只读探针。探测不创建会话，也不切换运行模式。"""
    result = {"available": False, "status": "unavailable", "doctor": None, "mode": None}

    def unavailable(reason):
        return {**result, "reason": reason}

    def call(*args):
        return cli_func(*args) if cli_func else cli(*args, timeout=6)

    try:
        result["executable"] = find_cli()
        doctor = result["doctor"] = call("doctor")
        if not isinstance(doctor, dict) or doctor.get("connected") is not True:
            return unavailable("本机 EDA 客户端未运行或未连接")
        if (
            doctor.get("versionMatch") is not True
            or doctor.get("bridgeVersion") != EDA_VERSION
        ):
            return unavailable(f"客户端或桥接版本不匹配，需要 {EDA_VERSION}")
        reply = call("mode", "query")
        mode = result["mode"] = reply.get("mode") if isinstance(reply, dict) else None
        if mode not in ("OFFLINE", "HALF_OFFLINE"):
            return unavailable("在线模式或模式未知，仅允许 OFFLINE 或 HALF_OFFLINE")
    except FileNotFoundError:
        return unavailable("未安装或找不到 EDA CLI，请检查 KELVINSCOPE_EDA_CLI 和 PATH")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        return unavailable(f"客户端未运行或探测失败 · {str(exc)[:240]}")
    return {
        **result,
        "available": True,
        "status": "available",
        "reason": f"{EDA_VERSION} · {mode}",
    }


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


@contextmanager
def session(entry=None):
    def active():
        return {
            s["sessionId"]: s for s in cli("session", "list") if s["status"] != "closed"
        }

    busy = active()

    def owned(key, info):
        return (
            key
            and key not in busy
            and info
            and info.get("origin") == "cli"
            and info.get("headless") is True
            and (
                entry is None
                or (info.get("path") and Path(info["path"]).resolve() == entry)
            )
        )

    args = ["open", "--headless", "true"]
    if entry:
        args.extend(["--path", entry.as_posix()])
    sid = None
    try:
        try:
            opened = cli(*args)["sessionId"]
        except (RuntimeError, KeyError, TypeError):
            # open 超时也可能已生效。只认本次唯一临时路径，不猜测空白会话归属。
            if entry:
                matches = [key for key, info in active().items() if owned(key, info)]
                if len(matches) == 1:
                    sid = matches[0]
            raise
        require(
            owned(opened, active().get(opened)),
            "未取得本次独立 CLI 会话或目标工程路径不符",
        )
        sid = opened
        yield sid
    finally:
        if sid is not None:
            info = active().get(sid)
            if info:
                require(owned(sid, info), "会话归属已变化，未关闭其他会话")
                closed = cli("session", "close", "--session", sid, "--destroy")
                require(closed.get("status") == "closed", "关闭本次会话失败")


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


def capture(source, project, doc, *, delivery_copy, trace_path, stage):
    trace = {"tool": "kelvinscope.revalidation", "steps": []}
    probe = probe_eda_revalidation()
    require(probe["available"], probe["reason"])
    doctor, mode = probe["doctor"], probe["mode"]

    def save_trace():
        _write(
            trace_path, json.dumps(trace, ensure_ascii=False, allow_nan=False, indent=2)
        )

    stage("核对客户端与本地项目目录")
    with session() as sid:
        loc = cli(
            "invoke",
            "--session",
            sid,
            "--code",
            "return {root:await eda.sys_FileSystem.getProjectsPaths(),client:eda.sys_Environment.isClient(),version:eda.sys_Environment.getEditorCurrentVersion()}",
        )
    require(
        loc["client"] is True
        and loc["version"] == doc.head["editVersion"] == "4.1.126",
        "未标定的编辑版本",
    )
    roots = [Path(p).resolve(strict=True) for p in loc["root"]]
    root = next((p for p in roots if p.is_dir() and not p.is_relative_to(source)), None)
    require(root is not None, "无法确定隔离工程目录")
    stage("复制完整工程并核对输入")
    expected = source_fills(doc, allow_missing=True)
    parent_ids = {r.id for r in doc.active("POUR")}
    require(parent_ids and expected.keys() <= parent_ids, "覆铜父边界或现有缓存缺失")
    with tempfile.TemporaryDirectory(dir=root, prefix="ks-verify-") as td:
        copy = shutil.copytree(source, Path(td), dirs_exist_ok=True, symlinks=True)
        require(snapshot(copy) == snapshot(source), "完整副本与原工程文件不符")
        entry = (copy / project["entry"]).resolve()
        require(
            read_project(entry)[0]["files"] == project["files"], "复制期间输入已改变"
        )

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

                try:
                    outer = invoke(args)
                except RuntimeError as exc:
                    # 进程超时不能推断写入失败。只读回，不重复触发重铺或保存。
                    outer = {
                        "ok": False,
                        "error": {"code": "REQUEST_TIMEOUT", "message": str(exc)},
                    }
                step_name = "rebuild_and_save" if rebuild else "reopen_drc_cam"
                trace["steps"].append(
                    {"stage": step_name, "session": sid, "cli_outer": outer}
                )
                save_trace()
                if outer.get("ok") is not True:
                    error = outer.get("error") or {}
                    if rebuild or (
                        isinstance(error, dict)
                        and error.get("code") == "REQUEST_TIMEOUT"
                    ):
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
                        "CLI/接口复验失败，未重复写入。"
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
                    result["board"].get("parentProjectUuid")
                    == result["project"]["uuid"],
                    "PCB 所属工程与当前工程身份不符",
                )
                return result

        stage("重铺并保存隔离副本")
        before = run(True)
        stage("保存并核对落盘覆铜")
        require(before.get("save") is True, "副本保存失败")
        verify_records(expected, before["before"], "编辑器初读")
        require(
            {x["parent"] for x in before["rebuilt"]} == parent_ids,
            "重铺后填充父边界不完整",
        )
        _, saved_docs = read_project(entry)
        saved_fills = source_fills(saved_docs["PCB", doc.id])
        verify_records(saved_fills, before["rebuilt"], "重铺保存后磁盘回读")
        require(saved_fills.keys() == parent_ids, "保存后仍有覆铜填充缺失")
        stage("重开副本、执行 DRC 与 Gerber 导出")
        after = run(False)
        require(
            after["project"]["uuid"] == before["project"]["uuid"],
            "保存重开后工程身份变化",
        )
        verify_records(saved_fills, after["reloaded"], "重开回读")
        require(after.get("drc") is True, "副本未通过编辑器 DRC")
        require(
            source_fills(read_project(entry)[1]["PCB", doc.id]) == saved_fills,
            "重开后磁盘缓存已变化",
        )
        stage("读取 Gerber 与钻孔文件")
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
        stage("核对交付副本")
        copied = snapshot(copy)
        shutil.copytree(copy, delivery_copy, symlinks=True)
        require(snapshot(delivery_copy) == copied, "交付副本与重开工程不一致")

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
    return (
        files,
        final_project["files"],
        {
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
        },
    )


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
            f"第 {layer} 层制造铜岛或面积差异超限 · {row['metal']['xor_ratio']:.6g}",
        )
        print(layer, len(islands), row["metal"]["xor_ratio"], flush=True)
    return {
        "drills": diff,
        "endpoints": len(board["pads"]) + len(board["vias"]),
        "layers": layers,
        "units": builder.verified_units,
        "stack": stack,
    }


def snapshot(root):
    """覆盖清单之外的文件；不沿链接或 Windows 目录联接跨出工程。"""
    result = {}

    def visit(folder):
        for path in folder.iterdir():
            require(
                not path.is_symlink()
                and not getattr(path, "is_junction", lambda: False)(),
                f"隔离复验不跟随工程内链接 · {path.relative_to(root)}",
            )
            if path.is_dir():
                visit(path)
            else:
                require(path.is_file(), f"工程包含特殊文件 · {path.name}")
                with path.open("rb") as stream:
                    result[path.relative_to(root).as_posix()] = file_digest(
                        stream, "sha256"
                    ).hexdigest()

    visit(root)
    return result


def run_revalidation(
    source,
    *,
    copy_to,
    output,
    pcb=None,
    cache=False,
    progress=None,
    cancelled=None,
    expected_digest=None,
):
    """在成功核对交付文件、原工程及 v2 凭据后才发布正式文件。"""
    entry = project_entry(source)
    require(entry.suffix.lower() == ".eprj3", "重铺复验只支持 .eprj3 文件夹工程")
    root = entry.parent
    delivery = Path(copy_to).expanduser().resolve()
    target = Path(output).expanduser().resolve()
    trace_path = target.with_suffix(".cli.json")
    cam_path = target.with_name(target.stem + "-manufacturing.zip")
    failure = target.with_name(target.stem + "-failure.json")
    require(
        not target.is_relative_to(root)
        and not delivery.is_relative_to(root)
        and not root.is_relative_to(delivery)
        and not target.is_relative_to(delivery)
        and target.suffix == ".json"
        and not any(
            p.exists() or p.is_symlink()
            for p in (delivery, target, trace_path, cam_path, failure)
        ),
        "请在输入目录之外指定全新的隔离副本、凭据和日志路径",
    )
    require(__debug__, "制造层解码必须启用断言")
    original = snapshot(root)
    project, docs = read_project(entry)
    matches = [
        d
        for d in docs.values()
        if d.type == "PCB"
        and (not pcb or pcb == d.id or pcb == d.one("META").get("title"))
    ]
    require(len(matches) == 1, "请为多板工程指定唯一的 PCB UUID 或名称")
    doc = matches[0]
    require(doc.head.get("editVersion") == "4.1.126", "未标定的编辑版本")
    source_digest = digest(project["files"])
    require(
        expected_digest is None or source_digest == expected_digest,
        "INPUT_CHANGED · 复验输入与当前工作区不符",
    )
    current = "本机 EDA 环境探测"

    def stage(name):
        nonlocal current
        current = name
        if progress:
            progress(name)
        else:
            print(name, flush=True)
        if cancelled and cancelled():
            raise InterruptedError("复验已取消")

    target.parent.mkdir(parents=True, exist_ok=True)
    delivery.parent.mkdir(parents=True, exist_ok=True)
    try:
        stage(current)
        files, saved_files, editor = capture(
            root,
            project,
            doc,
            delivery_copy=delivery,
            trace_path=trace_path,
            stage=stage,
        )
        stage("交付副本摘要复核")
        delivered_entry = delivery / entry.name
        final, documents = read_project(delivered_entry)
        require(final["files"] == saved_files, "交付副本与重开后文件摘要不同")
        final_digest = digest(final["files"])
        require(
            final_digest != source_digest,
            "保存前后输入摘要相同，无法把凭据单独绑定到副本",
        )
        board = documents["PCB", doc.id]
        stage("Gerber 与钻孔对称差、铜岛和端点核对")
        comparison = compare_cam(final, documents, board, files)
        with zipfile.ZipFile(
            cam_path, "x", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        stage("凭据与工程身份复核")
        issued, expires = proof_times()
        proof = dict(
            method=METHOD,
            input_sha256=final_digest,
            source_input_sha256=source_digest,
            pcb=doc.id,
            edit_version=board.head["editVersion"],
            eda_version=EDA_VERSION,
            created_at_utc=issued,
            expires_at_utc=expires,
            manufacturing_archive=cam_path.name,
            manufacturing_archive_sha256=sha256(cam_path.read_bytes()).hexdigest(),
            **editor,
            **comparison,
        )
        proof["checksum"] = digest(proof)
        text = json.dumps(proof, ensure_ascii=False, allow_nan=False, indent=2)
        local = proof_path(final, doc.id) if cache else None
        if local:
            require(
                not any(local.resolve().is_relative_to(p) for p in (root, delivery)),
                "缓存目录不能位于原工程或交付工程内",
            )
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".ks-proof-") as tmp:
            pending = Path(tmp) / "pending"
            pending.write_text(text, encoding="utf8", newline="\n")
            read_proof(final, board, comparison["stack"], pending)
            require(
                snapshot(root) == original, "INPUT_CHANGED · 复验期间原工程发生变化"
            )
            require(
                read_project(delivered_entry)[0]["files"] == saved_files,
                "交付副本在核验后发生变化",
            )
            stage("签发隔离副本凭据")
            if os.name == "nt":
                pending.rename(target)
            else:
                os.link(pending, target)
    except Exception as exc:
        diagnostic = f"{current} · {exc}"
        try:
            unchanged = snapshot(root) == original
            if not unchanged:
                diagnostic += " · INPUT_CHANGED 原工程文件发生变化"
            retained = "unverified"
            if (
                unchanged
                and not delivery.exists()
                and not isinstance(exc, InterruptedError)
            ):
                shutil.copytree(root, delivery, symlinks=True)
                retained = "unmodified_source_copy"
            with failure.open("x", encoding="utf8") as stream:
                json.dump(
                    {
                        "status": "BLOCKED",
                        "stage": current,
                        "source_input_sha256": source_digest,
                        "pcb": doc.id,
                        "eda_version": EDA_VERSION,
                        "error": diagnostic,
                        "proof_generated": False,
                        "source_unchanged": unchanged,
                        "cli_trace": trace_path.name if trace_path.exists() else None,
                        "delivered_copy_status": retained
                        if delivery.exists()
                        else "none",
                    },
                    stream,
                    ensure_ascii=False,
                    indent=2,
                )
        except (OSError, ValueError) as log_error:
            diagnostic += f" · 失败记录未完成 · {log_error}"
        raise ValueError(diagnostic) from exc

    if local:
        try:
            local.parent.mkdir(parents=True, exist_ok=True)
            _write(local, text)
        except OSError as exc:
            print(f"已签发凭据，写入可选缓存失败 · {exc}", flush=True)
    print(f"复验通过 · {target}", flush=True)
    return {
        "status": "PASS",
        "proof": str(target),
        "proof_sha256": sha256(text.encode("utf8")).hexdigest(),
        "path": str(delivered_entry),
        "delivery_copy": str(delivery),
        "source_input_sha256": source_digest,
        "input_sha256": final_digest,
        "pcb": doc.id,
    }


def main(argv=None):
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
    args = parser.parse_args(argv)
    run_revalidation(
        args.source,
        pcb=args.pcb,
        copy_to=args.copy_to,
        output=args.output,
        cache=args.cache,
    )


if __name__ == "__main__":
    main()
