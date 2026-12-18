"""只读 A–E 阶段。阶段完成和物理可信度分别记录。"""

import gc
import re
import time
import traceback
from collections import Counter
from pathlib import Path

from ..api import finish_board, prepare_builder, serialize
from ..board import schematic_index
from ..chains import identify
from ..connectivity import connect
from ..detection import detect
from ..parser import issue, project_entry, read_project
from ..proof import digest
from . import STAGES, read, save
from .runner import fail, memory_stats


def status(log):
    levels = {d["level"] for d in log}
    return "BLOCKED" if "error" in levels else "WARN" if "warning" in levels else "PASS"


def geometry(board, row, doc):
    counts = Counter(x["type"] for x in board["primitives"] if x["role"] == "copper")
    info = {
        k: board.get(k)
        for k in (
            "name",
            "board",
            "stack",
            "size_mm",
            "edit_version",
            "pour_checks",
            "pour_proof",
        )
    }
    components = board["components"]
    info.update(
        primitives=counts,
        cuts=len(board["cuts"]),
        components=len(components),
        pads=len(board["pads"]),
        vias=len(board["vias"]),
        rotated=sum(bool(c["angle"]) for c in components),
        bottom=sum(c["layer"] == 2 for c in components),
        pours=len(doc.active("POUR")),
        accepted=sum(x["accepted"] for x in board["pour_checks"]),
        layers=[l for l in board["layers"] if l["id"] in board["stack"]],
    )
    row.update(geometry=info, diagnostics=board["diagnostics"])
    if any(
        x["code"] == "BAD_PRIMITIVE"
        and any(t in x["message"] for t in ("未支持", "待核实", "未知", "未确认"))
        for x in board["diagnostics"]
    ):
        return "UNSUPPORTED"
    if not info["size_mm"] or info["pours"] != info["accepted"]:
        return "BLOCKED"
    return status(board["diagnostics"])


def connectivity(b, row):
    row["connectivity"] = {
        "counts": b["counts"],
        "links": len(b["links"]),
        "pads_on_copper": sum(bool(x["islands"]) for x in b["pads"]),
        "pad_contacts": sum(bool(x.get("contacts")) for x in b["pads"]),
        "holes": sum(x["holes"] for x in b["islands"]),
        "broken": [x["name"] for x in b["nets"] if len(x["regions"]) > 1],
        "shorts": sum(x["code"] == "NET_CONTACT" for x in b["diagnostics"]),
        "blocked": b["blocked"],
        "layers": [
            {
                "layer": k,
                "area_mm2": sum(x["area_mm2"] for x in b["islands"] if x["layer"] == k),
            }
            for k in b["stack"]
        ],
    }
    return (
        "BLOCKED"
        if b["blocked"] or row["stages"]["B"] not in ("PASS", "WARN")
        else status(b["diagnostics"])
    )


def matched(value, item, row):
    return (
        value.get("sample_id") == item["sample_id"]
        and value.get("pcb") == row["uuid"]
        and value.get("input_sha256") == item["project_sha256"]
    )


def recognition(b, row, item, refs, project):
    detect(b, {})
    auto = row["automatic"] = {
        "shunts": b["shunts"],
        "amplifiers": [],
        "channels": None,
        "missing": [],
    }
    for c in b["components"]:
        a = c["attributes"]
        text = " ".join(
            str(a.get(k, ""))
            for k in ("Description", "LCSC Part Name", "Type", "Manufacturer Part")
        )
        hint = re.search(
            r"电流(?:分流|检测|感测|采样|监测)|current (?:sense|shunt|monitor)|放大器数|\bINA\d+",
            text,
            re.IGNORECASE,
        )
        if hint and not any(s["id"] == c["id"] for s in b["shunts"]):
            auto["amplifiers"].append(
                {
                    "ref": c["ref"],
                    "part": c["part"],
                    "hint": hint.group(),
                    "source": c["source"],
                }
            )
    diag = row["diagnostics"]
    state = "NEEDS_REVIEW"
    if "netlist" in refs:
        try:
            nets = read(Path(refs["netlist"]))
            if nets["uuid"] != b["uuid"] or any(
                nets["files"].get(k) != v for k, v in project["files"].items()
            ):
                raise ValueError("工程摘要或板身份不匹配")
            for side in ("schematic", "pcb"):
                if (
                    not isinstance(nets[side]["components"], dict)
                    or not nets[side]["components"]
                ):
                    raise ValueError("缺少有效器件网表")
            auto["dual_netlist"] = True
            auto["differential_pins"] = []
            for c in nets["schematic"]["components"].values():
                pins = list(c["pinInfoMap"].values())
                if any(re.search(r"IN[+−-]$", x["name"], re.IGNORECASE) for x in pins):
                    auto["differential_pins"].append(
                        {
                            "ref": c["props"]["Designator"],
                            "pins": [
                                {k: x[k] for k in ("number", "name", "net")}
                                for x in pins
                            ],
                        }
                    )
            try:
                found = identify({"project": project, "pcbs": [b]}, nets)
            except ValueError as exc:
                issue(diag, "CHAIN_REVIEW", exc, b["source"], "warning")
                state = (
                    "UNSUPPORTED"
                    if str(exc).startswith("未找到直连")
                    else "NEEDS_REVIEW"
                )
            else:
                auto["channels"] = found["channels"]
                auto["physical_review"] = b["blocked"]
                state = "NEEDS_REVIEW" if b["blocked"] else "PASS"
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            IndexError,
        ) as exc:
            auto.pop("dual_netlist", None)
            issue(diag, "NETLIST_REVIEW", exc, b["source"], "warning")
            auto["missing"].append("匹配且完整的双网表")
    else:
        auto["missing"].append("双网表")
    if not auto["channels"]:
        auto["missing"].extend(
            ["正负采样端与极性", "电流入口和出口", "输出与 ADC 接收端", "通道数"]
        )
    if "label" in refs:
        try:
            label = read(Path(refs["label"]))
            if (
                not matched(label, item, row)
                or label["review"] != "confirmed"
                or label["source"] not in ("manual", "independent")
                or not label["evidence"]
            ):
                raise ValueError("独立标注未复核或身份不匹配")
            expected = label["confirmed"]
            if expected.get("shunts_complete") is True:
                truth = {s["ref"] for s in expected["shunts"]}
                predictions = {s["ref"] for s in auto["shunts"]}
                row["shunt_review"] = {
                    "correct": sorted(truth & predictions),
                    "false_positive": sorted(predictions - truth),
                    "missed": sorted(truth - predictions),
                }
            if expected.get("channels_complete") is True:
                truth = {(s["shunt"], s["amp"]) for s in expected["channels"]}
                found = {(s["shunt"], s["amp"]) for s in auto["channels"] or []}
                if auto.get("dual_netlist"):
                    row["channel_review"] = {
                        "correct": sorted(truth & found),
                        "false_positive": sorted(found - truth),
                        "missed": sorted(truth - found),
                    }
                if not truth and not found and not auto["shunts"]:
                    state = "NOT_APPLICABLE"
            row["independent_label"] = label
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            issue(diag, "LABEL_REVIEW", exc, b["source"], "warning")
    return state


def quantitative(b, row, item, refs, folder):
    missing = row["missing"] = []
    if b["blocked"] or row["stages"]["C"] not in ("PASS", "WARN"):
        missing.append("可信几何和物理连通")
    if row["geometry"]["pours"] and not b.get("pour_proof"):
        missing.append("匹配的重铺及制造层凭据")
    if "case" not in refs:
        if row["stages"]["D"] == "NOT_APPLICABLE":
            return "NOT_APPLICABLE"
        missing.extend(
            [
                "已确认端口及接触",
                "材料与层叠",
                "激励和电流方向",
                "取样极性或适用的电阻模型",
                "网格配置",
            ]
        )
        return "BLOCKED"
    try:
        case = read(Path(refs["case"]))
        if not matched(case, item, row):
            raise ValueError("工况与工程摘要、编号或板身份不符")
        cfg = dict(case["config"])
        mode = case["mode"]
        if mode not in ("assumption", "confirmed") or not case["evidence"]:
            raise ValueError("缺少工况性质或证据")
        if (
            cfg.get("pcb") not in (b["uuid"], b["name"])
            or cfg.get("input_sha256", item["project_sha256"]) != item["project_sha256"]
        ):
            raise ValueError("配置目标板或摘要不符")
        row["case"] = case
        for key in ("material", "ports", "contact", "excitation", "direction"):
            if not case["basis"].get(key):
                missing.append(key)
        if "channels" in cfg and not case["basis"].get("polarity"):
            missing.append("polarity")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        issue(row["diagnostics"], "CASE_INPUT", exc, b["source"])
        return "BLOCKED"
    if missing:
        return "BLOCKED"
    from ..dc.model import DCError
    from ..dc.solve import solve_board

    opt = cfg.pop("optimization", None)
    try:
        result = solve_board(b, cfg)
        last = result["levels"][-1]
        target = f"pcb-{item['active']}-solve.json"
        save(folder / target, serialize(result))
        num = row["numeric"] = {
            "mode": mode,
            "status": result["status"],
            "file": target,
            "checks": result["checks"],
            "levels": len(result["levels"]),
            "matrix": last.get("matrix"),
            "closure_ma_per_a": last.get("attribution", {}).get("closure_ma_per_a"),
        }
        if opt is not None and cfg.get("engine") == "differential":
            from ..dc.optimization import optimize_board

            recommendation = optimize_board(b, case["config"])
            target = f"pcb-{item['active']}-optimization.json"
            save(folder / target, serialize(recommendation))
            num["optimization"] = target
        if result["status"] not in ("verified", "stable"):
            return "NEEDS_REVIEW"
        return "WARN" if mode == "assumption" else "PASS"
    except DCError as e:
        issue(row["diagnostics"], e.code, e, b["source"])
        return "BLOCKED"


def evaluate(path, refs, item, folder, checkpoint):
    start = time.monotonic()
    try:
        entry = project_entry(path)
        if entry.suffix.lower() != ".eprj3":
            fail(item, "UNSUPPORTED", "FORMAT", "仅接受 .eprj3 文件夹工程")
            return
        project, docs = read_project(entry)
    except (OSError, ValueError) as exc:
        fail(item, "BLOCKED", "INPUT", str(exc))
        return
    sch = schematic_index(project, docs)
    boards = [d for d in docs.values() if d.type == "PCB"]
    if not boards:
        issue(
            project["diagnostics"], "NO_PCB", "没有有效 PCB 文档", {"file": entry.name}
        )
    pre_diags = list(item.get("diagnostics", []))
    pcb_records = sum(
        sum(d["records"].values())
        for d in project["documents"]
        if d["type"] == "PCB" and not d["deleted"]
    )
    item.update(
        project_sha256=digest(project["files"]),
        entry=entry.name,
        profile=project["profile"],
        metadata=project["metadata"],
        name=item["name"] or project["name"],
        diagnostics=pre_diags + list(project["diagnostics"]),
        stage_a_scale={
            "documents": len(project["documents"]),
            "pcbs": len(boards),
            "pcb_records": pcb_records,
        },
        documents=[
            {
                k: d[k]
                for k in (
                    "uuid",
                    "type",
                    "version",
                    "edit_version",
                    "source",
                    "deleted",
                    "records",
                )
            }
            for d in project["documents"]
        ],
        A=status(project["diagnostics"]),
        read_seconds=time.monotonic() - start,
    )
    for doc in boards:
        item["pcbs"].append(
            {
                "uuid": doc.id,
                "name": project["profile"]["pcbs"].get(doc.id, {}).get("title", doc.id),
                "diagnostics": [],
                "stages": dict.fromkeys(STAGES, "NOT_RUN") | {"A": item["A"]},
                "seconds": {},
                "c_phases": {},
            }
        )
    limit = item["parameters"]["stage"]
    doc_keys = set(docs)
    for index in range(len(boards)):
        doc = boards[index]
        doc_id = doc.id
        row = item["pcbs"][index]
        info = refs.get(doc_id, {})
        item["active"] = index
        board = None
        for step in STAGES[1 : STAGES.index(limit) + 1]:
            item["stage"] = step
            item["substage"] = None
            checkpoint()
            t = time.monotonic()
            try:
                if step == "B":
                    board = prepare_builder(
                        doc, project, docs, sch, info.get("proof")
                    ).build()
                    value = geometry(board, row, doc)
                    # 最后一张板完成 B 阶段后，原始文档流与原理图索引不再需要，提前释放内存。
                    boards[index] = None
                    doc = None
                    if index == len(boards) - 1:
                        docs = doc_keys
                        sch = None
                        gc.collect()
                elif step == "C":

                    def on_phase(event, phase, seconds, detail, row=row):
                        if event == "start":
                            item["substage"] = phase
                            row["substage"] = phase
                            checkpoint()
                            return
                        stats = memory_stats() or {}
                        rec = {"seconds": seconds}
                        if stats.get("ws_bytes") is not None:
                            rec["ws_mib"] = round(stats["ws_bytes"] / 2**20, 2)
                        if stats.get("peak_bytes") is not None:
                            rec["peak_ws_mib"] = round(stats["peak_bytes"] / 2**20, 2)
                        if stats.get("commit_bytes") is not None:
                            rec["commit_mib"] = round(stats["commit_bytes"] / 2**20, 2)
                        if detail:
                            rec.update(detail)
                        row["c_phases"][phase] = rec
                        checkpoint()

                    connect(board, on_phase=on_phase)
                    item["substage"] = None
                    row.pop("substage", None)
                    finish_board(board, project, docs, {}, detect_shunts=False)
                    value = connectivity(board, row)
                    row["layers_file"] = f"pcb-{index}-layers.json"
                    save(
                        folder / row["layers_file"],
                        {
                            "uuid": doc_id,
                            "units": "mm",
                            "stack": board["stack"],
                            "layers": row["geometry"]["layers"],
                            "islands": [
                                {k: v for k, v in island.items() if k != "geometry"}
                                for island in board["islands"]
                            ],
                            "links": board["links"],
                            "nets": board["nets"],
                            "pads": [
                                {
                                    k: p.get(k)
                                    for k in (
                                        "id",
                                        "ref",
                                        "num",
                                        "layer",
                                        "layers",
                                        "net",
                                        "angle",
                                        "center_mm",
                                        "contacts",
                                        "islands",
                                        "source",
                                    )
                                }
                                for p in board["pads"]
                            ],
                        },
                    )
                    # 若后续无需进入定量求解（无工况、已阻断或未到 E），释放大体积未钻孔原图元与钻孔。
                    if limit != "E" or "case" not in info or board["blocked"]:
                        board["primitives"] = []
                        board["cuts"] = []
                        gc.collect()
                elif step == "D":
                    value = recognition(board, row, item, info, project)
                else:
                    value = quantitative(board, row, item, info, folder)
                row["stages"][step] = value
            except Exception:  # noqa: BLE001 -- 保留 PCB 异常和阶段，继续下一张板
                fail(item, "ERROR", "EXCEPTION", traceback.format_exc())
                break
            finally:
                row["seconds"][step] = round(time.monotonic() - t, 5)
        item["substage"] = None
        board = None
        gc.collect()
    states = {item["A"]} | {
        state for b in item["pcbs"] for state in b["stages"].values()
    }
    item["status"] = next(
        k
        for k in ("ERROR", "BLOCKED", "UNSUPPORTED", "NEEDS_REVIEW", "WARN", "PASS")
        if k in states
    )
