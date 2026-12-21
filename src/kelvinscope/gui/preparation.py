"""桌面分析准备摘要。只解释证据，不修改板、诊断、工况或求解门禁。"""

from ..batch.stages import status
from ..provenance import build_source_summary
from ..source_display import (
    display_items,
    source_label,
    source_location,
    source_preview,
)

LABELS = {"BLOCKED": "已阻断", "NEEDS_REVIEW": "需复核", "PASS": "已确认"}
STAGES = {
    "A": "工程读取",
    "B": "几何重建",
    "C": "物理连通",
    "D": "采样识别",
    "E": "定量分析",
}


def _location(d, fallback):
    src = d.get("source") or {}
    parts = [str(src[k]) for k in ("file", "line") if src.get(k)]
    if src.get("id") and src["id"] not in d.get("pads", []):
        parts.append(str(src["id"]))
    if d.get("pads"):
        parts.append("焊盘 " + " / ".join(d["pads"]))
    if d.get("layers"):
        parts.append(" / ".join(f"L{layer}" for layer in dict.fromkeys(d["layers"])))
    if d.get("gap_mm"):
        parts.append(
            "缺口 (mm) " + " → ".join(f"({x:.6g}, {y:.6g})" for x, y in d["gap_mm"])
        )
    elif d.get("xy_mm"):
        parts.append("定位 (mm) " + ", ".join(f"{v:.6g}" for v in d["xy_mm"]))
    return " · ".join(parts) or fallback


def _open(board, d, verified, diagnostics):
    """missing_pours 只表示同网。结论必须另有 C6 实体区和候选接触证据。"""
    review = ("NEEDS_REVIEW", "断路成因证据不足", "复核铜面、缺口及焊盘归属")
    net = d.get("net")
    if not net or len(d.get("pads", [])) != 2 or len(d.get("islands", [])) != 2:
        return review
    islands = {i["id"]: i for i in board.get("islands", []) if i["net"] == net}
    pads = {p["id"]: p for p in board.get("pads", []) if p["net"] == net}
    if not d.get("source") or pads.get(d["pads"][0], {}).get("source") != d["source"]:
        return review
    regions = []
    for pid, idx in zip(d["pads"], d["islands"]):
        region = islands.get(idx, {}).get("region")
        if region is None or not any(
            islands.get(i, {}).get("region") == region
            for i in pads.get(pid, {}).get("islands", [])
        ):
            return review
        regions.append(region)
    if (
        regions[0] == regions[1]
        or not board.get("size_mm")
        or board.get("edit_version") != "4.1.126"
        or not d.get("gap_mm")
        or d.get("layers") != [islands[i]["layer"] for i in d["islands"]]
    ):
        return review
    checks = board.get("pour_checks", [])
    if any(
        x["level"] == "error" and x["code"] not in {"OPEN", "BAD_POURED", "NO_POURED"}
        for x in diagnostics
    ):
        return review
    if d.get("missing_pours"):
        match = board.get("open_review", {}).get(net, {})
        rejected = {
            c["parent"] for c in checks if c["net"] == net and c["accepted"] is False
        }
        if (
            match.get("parents") == d["missing_pours"]
            and rejected == set(d["missing_pours"])
            and match.get("pads") == d["pads"]
            and set(regions) <= set(match.get("regions", []))
            and match.get("after") == 1
        ):
            parents = "、".join(match["parents"])
            return (
                "NEEDS_REVIEW",
                (
                    f"衍生 OPEN · 缺同版凭据。仅在缓存对照中，焊盘导电区由 "
                    f"{len(match['regions'])} 个变为 1 个。对照覆铜 {parents}"
                ),
                "在隔离副本完成重铺与制造层复验，再生成匹配凭据并复查连通",
            )
        return review
    if (
        d.get("missing_pours") == []
        and board.get("blocked") is True
        and (verified or not checks)
        and "pour_checks" in board
        and not any(
            x["code"] in {"BAD_POURED", "NO_POURED", "OTHER_VERSION", "ORPHAN_CACHE"}
            for x in diagnostics
        )
    ):
        basis = "同版覆铜已复验" if checks else "无覆铜区"
        return (
            "BLOCKED",
            f"真实物理断路 · {basis}，焊盘分属导电区 {regions[0]}、{regions[1]}",
            "按缺口定位，检查走线、孔壁与焊盘接触",
        )
    return review


def summarize(
    board, project_diagnostics=(), *, state=None, ports=None, results=None, failure=""
):
    state = state or {}
    results = results or {}
    diagnostics = list(board.get("diagnostics", []))
    diagnostics.extend(d for d in project_diagnostics if d not in diagnostics)
    identity = f"{board.get('name', '当前板')} · {board.get('uuid', 'PCB 未知')}"
    rows = []

    def add(value, subject, evidence, action, diag=None, location=None):
        rows.append(
            {
                "status": value,
                "subject": subject,
                "evidence": evidence,
                "location": location or _location(diag or {}, identity),
                "action": action,
                "diagnostic": diag,
            }
        )

    stages = dict(board.get("stages", {}))
    for field in ("status", "review_status"):
        if field in board:
            stages[field] = board[field]
    for key, value in stages.items():
        if value not in ("PASS", "WARN"):
            blocked = value in ("ERROR", "BLOCKED", "UNSUPPORTED", "TIMEOUT")
            add(
                "BLOCKED" if blocked else "NEEDS_REVIEW",
                STAGES.get(key, "当前板"),
                f"{key} {value}".strip(),
                "查看相应阶段的诊断与缺项",
            )

    checks = board.get("pour_checks", [])
    proof = board.get("pour_proof") or {}
    verified = bool(
        checks
        and proof.get("sha256")
        and board.get("input_sha256")
        and proof.get("input_sha256") == board.get("input_sha256")
        and all(
            c.get("accepted") is True and c.get("verified_unit") in (1, 10)
            for c in checks
        )
        and any(
            d["code"] == "VERIFIED_POURS"
            and d.get("proof_sha256") == proof["sha256"]
            and d.get("source", {}).get("doc") == board.get("uuid")
            for d in board["diagnostics"]
        )
    )
    version = board.get("edit_version")
    if not board.get("size_mm"):
        add("BLOCKED", "板框缺失", "B · 无法限定铜域", "核对板框及闭合轮廓")
    if not board.get("islands"):
        add("BLOCKED", "缺失铜面", "C · 未恢复有效铜岛", "检查铜层、裁板与钻孔")
    if version != "4.1.126" or any(d["code"] == "OTHER_VERSION" for d in diagnostics):
        add(
            "BLOCKED",
            "格式版本未标定",
            f"OTHER_VERSION · {version or '版本不明'}",
            "等待同版制造层标定",
            next((d for d in diagnostics if d["code"] == "OTHER_VERSION"), None),
        )
    if (
        checks
        and not verified
        and (
            any(c.get("cache") for c in checks)
            or not any(d["code"] == "NO_POURED" for d in diagnostics)
        )
    ):
        add(
            "BLOCKED",
            "覆铜凭据",
            f"{len(checks)} 区 · 缺少或未通过同版重铺与制造层复验",
            "在隔离副本完成同版重铺和制造层复验，再载入匹配凭据",
        )
    for d in diagnostics:
        code = d["code"]
        target = str(d.get("net") or d.get("ref") or code)
        if d.get("layer") is not None:
            target += f" · L{d['layer']}"
        if d.get("parent"):
            target += f" · {d['parent']}"
        message = f"{code} · {d.get('message', '')}"
        if code == "OPEN":
            value, reason, action = _open(board, d, verified, diagnostics)
            add(value, f"OPEN · {target}", reason, action, d)
        elif code in ("NO_POURED", "BAD_POURED", "BAD_POUR_PROOF"):
            name = "缺失铜面" if code == "NO_POURED" else "覆铜未确认"
            add(
                "BLOCKED",
                f"{name} · {target}",
                message,
                "在隔离副本完成同版重铺、保存重开和制造层复验，勿用边框代替铜面",
                d,
            )
        elif code in ("NO_METAL", "NO_CONTACT"):
            add(
                "BLOCKED",
                f"缺失铜面 · {target}",
                message,
                "核查图元裁剪、钻孔和端子位置",
                d,
            )
        elif code != "OTHER_VERSION" and (
            d["level"] == "error" or code == "BLOCKED" or d.get("status") == "BLOCKED"
        ):
            add("BLOCKED", target, message, "查看诊断并核对源图元", d)
        elif code in (
            "VALUE_PART_CONFLICT",
            "CHAIN_REVIEW",
            "NETLIST_REVIEW",
            "ORPHAN_CACHE",
            "ISOLATED",
            "NEEDS_REVIEW",
        ) or "NEEDS_REVIEW" in (d.get("review_status"), d.get("status")):
            add(
                "NEEDS_REVIEW",
                target,
                message,
                "核对图元及工况，确认对目标回路的影响",
                d,
            )

    if board.get("blocked") is True or status(diagnostics) == "BLOCKED":
        if not any(r["status"] == "BLOCKED" for r in rows):
            add("BLOCKED", "板级检查", "解析或连通诊断阻断计算", "查看完整诊断")
    elif (
        board.get("blocked") is not False
        or "pour_checks" not in board
        or not all(c.get("accepted") is True for c in checks)
    ):
        add("NEEDS_REVIEW", "板级检查", "缺少几何或连通检查结果", "重新载入工程")
    elif not rows:
        basis = f"{len(checks)} 区同版覆铜已复验" if verified else "无覆铜区"
        add(
            "PASS",
            "工程与物理连通",
            f"{version} · {basis} · 无阻断诊断",
            "继续核对工况与端口",
        )

    if state.get("changed"):
        add("BLOCKED", "工程输入已变化", "原有诊断已失效", "重新打开工程")
    elif state.get("stale") or not state.get("confirmed", "demo" in state):
        reason = (
            "工程输入或软件版本变化，旧结果已失效"
            if state.get("stale")
            else state.get("source")
        )
        add(
            "NEEDS_REVIEW",
            "工况与端口",
            reason or "方向、材料及端口待确认",
            "打开配置，核对参数并确认",
        )
    elif ports:
        code = ports["code"]
        subject = "端口不连通" if code in ("OPEN", "PROBE_OPEN") else "工况与端口"
        action = (
            "按当前工况核对激励与接触假设"
            if ports["status"] == "PASS"
            else "核对工况、端口和导电区"
        )
        add(
            ports["status"],
            subject,
            f"{code} · {ports['message']}",
            action,
            location=ports["location"],
        )
    elif not board.get("blocked"):
        add(
            "NEEDS_REVIEW",
            "端口未核验",
            "缺少端口与导电区对应证据",
            "核对当前工况并重新载入",
        )
    if failure:
        add("BLOCKED", "本次计算失败", failure, "检查求解日志与工况")
    if any(x.get("status") in ("BLOCKED", "rejected") for x in results.values()):
        add("BLOCKED", "计算结果", "已有计算被拒绝", "查看计算诊断")
    compare = results.get("compare")
    if any(x.get("status") in ("review", "NEEDS_REVIEW") for x in results.values()) or (
        compare and (compare.get("review") or not compare.get("stable"))
    ):
        add(
            "NEEDS_REVIEW",
            "数值结果",
            "已有求解或对比结果待复核",
            "查看网格收敛及改板对比",
        )
    values = {r["status"] for r in rows}
    overall = (
        "已阻断"
        if "BLOCKED" in values
        else "需确认"
        if values != {"PASS"}
        else "可继续计算"
    )
    source_summary = build_source_summary(
        board, state.get("config"), state=state
    )
    # 来源项展示在同一准备摘要中，但不改变已有的计算门禁状态。这样假设
    # 参数会被明确标注，同时不会把历史工作流中可计算的板意外阻断。
    for item in display_items(source_summary):
        missing = item["source"] == "missing" and item["applicable"]
        rows.append(
            {
                "status": "NEEDS_REVIEW" if missing else "PASS",
                "source_item": item,
                "label": source_label(item),
                "subject": item["label"],
                "evidence": source_preview(item),
                "location": source_location(item),
                "action": "补充缺失输入" if missing else "点击查看依据" if item["applicable"] else "无需补充",
                "diagnostic": None,
            }
        )
    # 衍生 OPEN 已由 _open 核对未通过的父覆铜，纯物理断路不启动探针。
    needs_proof = not verified and (
        bool(checks)
        or any(
            d["code"] in {"BAD_POURED", "NO_POURED", "BAD_POUR_PROOF"}
            for d in diagnostics
        )
    )
    return {
        "status": overall, "items": rows, "source_summary": source_summary,
        "needs_revalidation": needs_proof,
    }
