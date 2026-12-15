"""便携只读采集。所有结果在独立目录生成，故障时也打包诊断。"""

import argparse
import csv
import hashlib
import json
import os
import platform
import sys
import traceback
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]


def choose():
    """只在双击启动时显示 Windows 的本地文件选择器。"""
    if os.name != "nt":
        return (
            input("输入 .eprj3 或 .eprj2 路径或工程目录，回车取消\n").strip().strip('"')
        )
    import ctypes as ct
    from ctypes import wintypes as w

    class OpenFile(ct.Structure):
        _fields_ = [
            ("lStructSize", w.DWORD),
            ("hwndOwner", w.HWND),
            ("hInstance", w.HINSTANCE),
            ("lpstrFilter", w.LPCWSTR),
            ("lpstrCustomFilter", w.LPWSTR),
            ("nMaxCustFilter", w.DWORD),
            ("nFilterIndex", w.DWORD),
            ("lpstrFile", w.LPWSTR),
            ("nMaxFile", w.DWORD),
            ("lpstrFileTitle", w.LPWSTR),
            ("nMaxFileTitle", w.DWORD),
            ("lpstrInitialDir", w.LPCWSTR),
            ("lpstrTitle", w.LPCWSTR),
            ("Flags", w.DWORD),
            ("nFileOffset", w.WORD),
            ("nFileExtension", w.WORD),
            ("lpstrDefExt", w.LPCWSTR),
            ("lCustData", w.LPARAM),
            ("lpfnHook", w.LPVOID),
            ("lpTemplateName", w.LPCWSTR),
            ("pvReserved", w.LPVOID),
            ("dwReserved", w.DWORD),
            ("FlagsEx", w.DWORD),
        ]

    buf = ct.create_unicode_buffer(32768)
    dialog = OpenFile(
        lStructSize=ct.sizeof(OpenFile),
        nMaxFile=len(buf),
        lpstrFile=ct.cast(buf, w.LPWSTR),
        lpstrTitle="KelvinScope · 选择 FOC 工程入口",
        lpstrFilter="嘉立创 EDA 专业版 (*.eprj3, *.eprj2)\0*.eprj3;*.eprj2\0\0",
        Flags=0x80000 | 0x1000 | 0x800 | 0x8 | 0x4,
    )
    if ct.windll.comdlg32.GetOpenFileNameW(ct.byref(dialog)):
        return buf.value
    if ct.windll.comdlg32.CommDlgExtendedError():
        return input("请选择路径，或将工程拖入此窗口并按回车\n").strip().strip('"')
    return ""


def write_json(file, data):
    file.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )


def digest(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def cell(v):
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + v
    return v


def tables(dest, result):
    """CSV 用表格软件可读的 UTF-8 BOM。原始值以 project.json 为准。"""

    def rows(title, header, extract):
        with (dest / (title + ".csv")).open("w", encoding="utf-8-sig", newline="") as f:
            out = csv.writer(f)
            out.writerow(["PCB", "PCB_UUID", *header.split()])
            for b in result["pcbs"]:
                for row in extract(b):
                    out.writerow([cell(x) for x in [b["name"], b["uuid"], *row]])

    rows(
        "components",
        "位号 型号 封装 商城编号 原值 阻值_Ω X_mm Y_mm 层 角度_度 图元ID",
        lambda b: (
            (
                c["ref"],
                c["part"],
                c["footprint"],
                c["lcsc"],
                c["value"],
                c["resistance_ohm"],
                *c["center_mm"],
                c["layer"],
                c["angle"],
                c["id"],
            )
            for c in b["components"]
        ),
    )
    rows(
        "pads",
        "位号 焊盘号 网络 X_mm Y_mm 层号 角度_度 镀孔 铜岛索引 直接接触 图元ID",
        lambda b: (
            (
                p["ref"],
                p["num"],
                p["net"],
                *p["center_mm"],
                p["layers"],
                p["angle"],
                p["plated"],
                p["islands"],
                p["contacts"],
                p["id"],
            )
            for p in b["pads"]
        ),
    )
    rows(
        "nets",
        "网络 有效 焊盘数 铜岛数 导电区数 面积_mm2 铜岛索引 导电区索引",
        lambda b: (
            (
                n["name"],
                n["active"],
                len(n["pads"]),
                len(n["islands"]),
                len(n["regions"]),
                n["area_mm2"],
                n["islands"],
                n["regions"],
            )
            for n in b["nets"]
        ),
    )
    rows(
        "islands",
        "网络 层号 铜岛索引 导电区索引 面积_mm2 内环数 图元数",
        lambda b: (
            (
                i["net"],
                i["layer"],
                i["id"],
                i["region"],
                i["area_mm2"],
                i["holes"],
                len(i["members"]),
            )
            for i in b["islands"]
        ),
    )
    rows(
        "shunts",
        "位号 电阻_mΩ 需确认 正端 负端 全部端子 依据 来源",
        lambda b: (
            (
                s["ref"],
                None if s["resistance_ohm"] is None else s["resistance_ohm"] * 1000,
                s["needs_confirmation"],
                s["positive"],
                s["negative"],
                s["pins"],
                s["reasons"],
                s["source"],
            )
            for s in b["shunts"]
        ),
    )
    rows(
        "links",
        "跨层图元ID 网络 层号 铜岛索引 孔壁接触",
        lambda b: (
            (x["id"], x["net"], x["layers"], x["islands"], x["contacts"])
            for x in b["links"]
        ),
    )

    def pours(b):
        cache = {x["parent"]: x for x in b["primitives"] if x["type"] == "POURED"}
        checks = {x["parent"]: x for x in b["pour_checks"]}
        for r in b["primitives"]:
            if r["type"] != "POUR":
                continue
            hit = cache.get(r["id"])
            meta = hit["calibration"] if hit else {}
            check = checks.get(r["id"], {})
            yield (
                r["id"],
                r["net"],
                r["layer"],
                r["source"]["line"],
                bool(hit),
                meta.get("mil_per_unit"),
                meta.get("contours"),
                meta.get("strokes"),
                hit["geometry"].area if hit else None,
                (check.get("cache") or {}).get("line"),
                r["source"]["ticket"],
                (check.get("cache") or {}).get("ticket"),
                check.get("early"),
                meta.get("bounds_delta_mm"),
                meta.get("check") or check.get("reason"),
            )

    rows(
        "pours",
        "边界ID 网络 层号 边界行 已重建 量纲_mil 闭合轮廓 描边 覆铜毛面积_mm2 缓存行 边界时钟 缓存时钟 时序可疑 包围盒最大差_mm 依据或拒绝原因",
        pours,
    )


def report(dest, result, run):
    project = result["project"]
    diagnostics = list(project["diagnostics"])
    run.update(
        version=result["version"],
        shapely=result["shapely"],
        entry=project["entry"],
        project=project["name"],
        input_sha256=project["files"],
        boards=[],
    )
    blocked = any(d["level"] == "error" for d in diagnostics)
    lines = [
        f"工程  {project['name']}   ·   {project['entry']}",
        f"KelvinScope {result['version']}   ·   Python {result['python']}   ·   Shapely {result['shapely']}",
        "计数来自成功读取的图元。阻断时部分几何可能不完整。",
    ]
    for b in result["pcbs"]:
        blocked |= b["blocked"]
        diagnostics.extend(
            dict(d, pcb_uuid=b["uuid"])
            for d in b["diagnostics"]
            if d not in project["diagnostics"]
        )
        counts = Counter(p["type"] for p in b["primitives"])
        meta = {
            k: b[k]
            for k in (
                "uuid",
                "name",
                "board",
                "edit_version",
                "stack",
                "counts",
                "blocked",
                "shunts",
                "ports",
            )
        }
        meta.update(
            size_mm=b.get("size_mm"),
            links=len(b["links"]),
            pour_proof=b.get("pour_proof"),
            primitives_by_layer_entry=counts,
        )
        run["boards"].append(meta)
        c = b["counts"]
        lines.extend(
            [
                "",
                f"{b['name']}  [{b['uuid']}]  "
                + ("存在阻断项" if b["blocked"] else "已解析"),
                f"编辑版本 {b['edit_version']}  ·  解析层号 {b['stack']}  ·  板框 {b.get('size_mm', '未知')} mm",
                f"器件 {c['components']}  焊盘 {c['pads']}  网络 {c['nets']}  线弧 {c['tracks']}  过孔 {c['vias']}",
                f"分层铜岛 {c['islands']}  跨层连接 {len(b['links'])}  覆铜边界 {counts['POUR']}  已重建 {counts['POURED']}",
                f"分流候选 {len(b['shunts'])} 个。请在 EDA 核对位号、阻值和端子。",
            ]
        )
        for s in b["shunts"]:
            pins = "，".join(f"{p['num']}→{p['net'] or '空网'}" for p in s["pins"])
            lines.append(
                f"  {s['ref']}  {s['resistance_ohm']} Ω  {pins}  "
                + ("待确认" if s["needs_confirmation"] else "人工指定")
            )
    run["diagnostic_counts"] = Counter(d["code"] for d in diagnostics)
    write_json(dest / "diagnostics.json", diagnostics)
    details = []
    for d in diagnostics:
        src = d.get("source", {})
        details.append(
            f"{d['level']} {d['code']}  {src.get('file', '')}:{src.get('line', '')}  {d['message']}"
        )
    (dest / "run.log").write_text("\n".join(details) or "无诊断\n", encoding="utf-8")
    lines += [
        "",
        "诊断汇总  " + str(dict(run["diagnostic_counts"])),
        *details[:15],
        "全部诊断见 diagnostics.json。铜岛、焊盘和网络请在 index.html 中核对。",
        "本次解析仅检查工程几何和连通性。独立复验凭据见 run.json 中的 pour_proof。未计算采样误差或电流。",
    ]
    (dest / "summary.txt").write_text("\n".join(lines), encoding="utf-8-sig")
    tables(dest, result)
    return int(blocked)


def self_test(analyze):
    base = ROOT / "outputs" / "EDA-test"
    a = analyze(base / "ICE-BREATH-555-R2-2752C")["pcbs"]
    fields = ("components", "pads", "nets", "tracks", "vias")
    if (
        len(a) != 1
        or a[0]["blocked"]
        or tuple(a[0]["counts"][k] for k in fields) != (27, 76, 18, 152, 23)
    ):
        raise RuntimeError("555 基准不符")
    if a[0]["size_mm"] != [54.864, 25.908] or not any(
        x["type"] == "POURED" and x["net"] == "GND" and x["layer"] == 2
        for x in a[0]["primitives"]
    ):
        raise RuntimeError("555 板框或覆铜异常")
    cards = analyze(base / "KelvinScope" / "ICE-KelvinScope-2752C")["pcbs"]
    blocked = {
        b["name"]: {d["code"] for d in b["diagnostics"]} for b in cards if b["blocked"]
    }
    if (
        len(cards) != 7
        or set(blocked) != {"K03-open", "K03-unfilled"}
        or "OPEN" not in blocked["K03-open"]
        or "NO_POURED" not in blocked["K03-unfilled"]
    ):
        raise RuntimeError("七图基准不符")
    print("PASS  555 计数、板框和底层 GND 正常。七图均可读取，断路和缺少覆铜均已检出。")
    print("自检仅验证便携环境，尚未读取你的 FOC 工程。")


def archive(dest):
    target = dest.with_suffix(".zip")
    with zipfile.ZipFile(
        target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=5
    ) as z:
        for f in sorted(dest.iterdir()):
            if f.is_file() and not f.is_symlink():
                z.write(f, f.name)
    with zipfile.ZipFile(target) as z:
        if z.testzip() is not None:
            raise OSError("结果 ZIP 校验失败")
    return target


def main():
    parser = argparse.ArgumentParser(
        description="KelvinScope · 只读检查全部 PCB 并生成结果包"
    )
    parser.add_argument("project", nargs="?")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--pour-proof", type=Path)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        from kelvinscope.api import analyze

        self_test(analyze)
        return 0
    name = args.project or choose()
    if not name:
        print("已取消，未读取工程。")
        return 0
    source = Path(name).resolve()
    project_root = source if source.is_dir() else source.parent
    base = (ROOT / "results").resolve()
    if source.suffix.lower() != ".eprj2" and base.is_relative_to(project_root):
        print("请把检测包解压到 FOC 工程目录以外，以免向输入目录写入。")
        return 2
    now = datetime.now().astimezone()
    dest = base / (
        "FOC-result-" + now.strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]
    )
    dest.mkdir(parents=True, exist_ok=False)
    run = {
        "started": now.isoformat(),
        "python": sys.version.split()[0],
        "os": platform.system(),
        "arch": platform.machine(),
        "input_name": source.name,
        "collector_sha256": digest(Path(__file__)),
    }
    print("正在只读分析全部 PCB，大型覆铜工程可能需要几分钟。", flush=True)
    print("本轮路径", dest, flush=True)
    try:
        from kelvinscope.api import analyze, export
        from kelvinscope.parser import loads

        config = loads(args.config.read_text("utf-8-sig")) if args.config else None
        result = analyze(source, config, pour_proof=args.pour_proof)
        export(result, dest, html=True)
        code = report(dest, result, run)
    except Exception:  # noqa: BLE001 - 在最外层记录完整异常并以失败码返回
        code = 2
        trace = (
            traceback.format_exc()
            .replace(str(project_root), "<project>")
            .replace(str(ROOT), "<kit>")
        )
        (dest / "error.log").write_text(trace, encoding="utf-8")
        print(trace, file=sys.stderr)
    run.update(exit_code=code, finished=datetime.now().astimezone().isoformat())
    write_json(dest / "run.json", run)
    target = archive(dest)
    print(
        [
            "已解析，请核对报告。",
            "存在阻断诊断，已保留可读结果。",
            "运行失败，已保留错误记录。",
        ][code]
    )
    print("请传回这个 ZIP 文件，内含设计数据，不会自动发送。")
    print(target, flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
