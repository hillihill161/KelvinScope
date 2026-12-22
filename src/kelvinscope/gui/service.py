"""桌面任务协议。仅子进程导入解析器和数值库，每次执行都有独立目录。"""

import csv
import hashlib
import html
import json
import logging
import os
import shutil
import struct
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

from .. import __version__
from ..provenance import (
    SUMMARY_SCHEMA,
    build_source_summary,
    source_html,
)

RESULT = {
    "solve": "dc.json",
    "optimize": "optimization.json",
    "compare": "comparison.json",
}
NAMES = {"solve": "直流分析", "optimize": "取样优化", "compare": "改板复算"}
SESSION_FORMAT = "kelvinscope.session.2"
LEGACY_SESSION_FORMAT = "kelvinscope.session.1"


def read(p):
    return json.loads(Path(p).read_text("utf-8-sig"))


def write(p, data):
    Path(p).write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        "utf8",
    )


def sha(p):
    with Path(p).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def config_digest(config):
    if not isinstance(config, dict):
        return None
    raw = json.dumps(
        config, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode("utf8")
    return hashlib.sha256(raw).hexdigest()


def persistent_provenance(state):
    """返回可写入 session.2 的来源快照。

    结果目录中的来源摘要仍按各次运行保存，session 只保存当前工作区快照，
    避免恢复时把历史结果冒充为当前输入。
    """
    summary = state.get("source_summary")
    if not isinstance(summary, dict):
        summary = state.get("provenance")
    if not isinstance(summary, dict):
        return {
            "schema": SUMMARY_SCHEMA,
            "parameters": [],
            "status": "needs_rebuild",
            "reason": "打开 session.1 时没有来源摘要，恢复工程后重建",
            "software_version": __version__,
        }
    parameters = []
    for original in summary.get("parameters", []):
        if not isinstance(original, dict):
            continue
        item = dict(original)
        item.setdefault("source_object", {})
        item.setdefault("raw_value", item.get("value"))
        item.setdefault("conversion", "旧来源摘要未记录转换依据")
        item.setdefault("source_type", item.get("source"))
        item.setdefault("original_value", item.get("raw_value"))
        item.setdefault("conversion_basis", item.get("conversion"))
        item.setdefault(
            "impact",
            "依赖该参数的定量计算或结论不可确认"
            if item.get("source") == "missing"
            else "用于当前模型输入和可追溯结论",
        )
        parameters.append(item)
    return {
        "schema": SUMMARY_SCHEMA,
        "parameters": parameters,
        "config_sha256": config_digest(state.get("config")),
        "input_stamps": state.get("stamps", []),
        "software_version": __version__,
        "session_source": state.get("source"),
        "status": "complete" if summary.get("parameters") else "needs_rebuild",
    }


def remove_save_temp(target, root):
    """只清理由本次任务名称唯一标记的原子保存目录。"""
    target = Path(target).expanduser().resolve()
    root = Path(root).resolve()
    temporary_dir = target.parent / f".{target.name}.{root.name}.save-tmp"
    if not temporary_dir.is_dir() or temporary_dir.is_symlink():
        return
    contents = list(temporary_dir.iterdir())
    if any(path.name != target.name or path.is_dir() for path in contents):
        return
    for path in contents:
        path.unlink(missing_ok=True)
    temporary_dir.rmdir()


def entry(path):
    from ..parser import project_entry

    p = project_entry(path)
    if p.suffix.lower() != ".eprj3":
        raise ValueError(
            "桌面工作区需要 .eprj3 文件夹工程。旧版单文件请使用可选 CLI 导入。"
        )
    return p


def fingerprint(path, proof="", pcb=""):
    from ..proof import proof_path

    p = entry(path)
    files = {p.name: sha(p)}
    for sub in ("pcb", "sch", "library", "lib"):
        for f in (p.parent / sub).rglob("*"):
            if f.is_file() and f.suffix.lower() in (
                ".epcb2",
                ".esch2",
                ".ecfg",
                ".esym2",
                ".efoo2",
                ".edev2",
            ):
                if not f.resolve().is_relative_to(p.parent):
                    raise ValueError("工程外引用 " + str(f))
                files[f.relative_to(p.parent).as_posix()] = sha(f)
    cache = Path(proof) if proof else proof_path({"files": files}, pcb)
    return {"files": files, "proof": sha(cache) if cache.is_file() else None}


def stamps(s):
    result = [fingerprint(s["path"], s.get("proof"), s["pcb"])]
    if s.get("after"):
        result.append(fingerprint(s["after"], s.get("after_proof"), s["pcb"]))
    return result


def destination(s, target, session_file=True):
    from ..parser import check_output

    target = Path(target).expanduser().resolve()
    if session_file and target.suffix.lower() != ".kscope":
        raise ValueError("分析项目必须保存为 .kscope 文件")
    for k in ("path", "after"):
        if s.get(k):
            source = Path(s[k]).expanduser()
            if source.exists():
                check_output(entry(source), target)
    if any(
        p.suffix.lower() == ".eprj3"
        for folder in target.parents
        for p in folder.glob("*.eprj3")
    ):
        raise ValueError("请将结果保存到 PCB 工程目录之外")
    return target


class RelocationRequired(ValueError):
    def __init__(self, items):
        self.items = items
        super().__init__("RELOCATE · 需要重新选择输入位置")


class CredentialRequired(RelocationRequired):
    def __init__(self, key, path, reason):
        label = "原版覆铜凭据" if key == "proof" else "改版覆铜凭据"
        self.reason = reason
        super().__init__([{"key": key, "label": label, "path": str(path)}])


def missing_inputs(s):
    missing = []
    for key, label in (("path", "原版工程"), ("after", "改版工程")):
        value = s.get(key)
        if value and not Path(value).exists():
            missing.append({"key": key, "label": label, "path": str(value)})
    for key, label in (("proof", "原版覆铜凭据"), ("after_proof", "改版覆铜凭据")):
        value = s.get(key)
        if value and not Path(value).is_file():
            missing.append({"key": key, "label": label, "path": str(value)})
    return missing


def relocate_candidates(s, target):
    base = Path(target).resolve().parent
    locations = s.get("locations", {})
    found = {}
    for key in ("path", "after"):
        old = s.get(key)
        if not old or Path(old).exists():
            continue
        meta = locations.get(key, {})
        root_name = meta.get("root_name")
        entry_name = meta.get("entry_name") or Path(old).name
        relative = meta.get("relative_path")
        candidates = ([base / relative] if relative else [])
        candidates += ([base / root_name] if root_name else []) + [base / entry_name, base]
        for candidate in candidates:
            if not candidate.exists():
                continue
            try:
                actual = entry(candidate)
            except (OSError, ValueError, TypeError):
                continue
            if actual.name == entry_name:
                found[key] = str(actual)
                break
    for key in ("proof", "after_proof"):
        old = s.get(key)
        if old and not Path(old).is_file():
            meta = locations.get(key, {})
            candidate = base / (meta.get("relative_path") or Path(old).name)
            if candidate.is_file():
                found[key] = str(candidate)
    return found


def apply_relocation(s, changes):
    for key, value in (changes or {}).items():
        if key in ("path", "after"):
            s[key] = str(entry(value))
        elif key in ("proof", "after_proof"):
            path = Path(value).expanduser().resolve()
            if not path.is_file():
                raise ValueError(f"{key} 凭据不存在: {path}")
            s[key] = str(path)


def input_locations(s, target):
    result = {}
    base = Path(target).resolve().parent
    previous = s.get("locations", {})

    def relative_path(path):
        try:
            return Path(os.path.relpath(path, base)).as_posix()
        except ValueError:
            return None

    for key in ("path", "after"):
        value = s.get(key)
        if not value:
            continue
        p = Path(value).expanduser()
        if p.exists():
            p = entry(p)
            location = {
                "root_name": p.parent.name,
                "entry_name": p.name,
                "relative_path": relative_path(p),
            }
            if location["relative_path"] is None:
                location["absolute_path"] = str(p.resolve())
        else:
            location = dict(previous.get(key, {}))
            location.setdefault("entry_name", p.name)
            location["absolute_path"] = str(p.resolve())
        result[key] = location
    for key in ("proof", "after_proof"):
        value = s.get(key)
        if value:
            p = Path(value).resolve()
            relative = relative_path(p)
            location = {"relative_path": relative}
            if relative is None:
                location["absolute_path"] = str(p)
            result[key] = location
        elif key in previous:
            result[key] = dict(previous[key])
    return result


def _port_shapes(board):
    """仅端口预检所需的原始几何，顺序与当前板的显示索引一致。"""
    yield board, "outline"
    for item in board["islands"]:
        yield item, "geometry"
    for item in board["primitives"]:
        if item["type"] == "PAD":
            yield item, "geometry"
    for item in board["pads"] + board["vias"]:
        if item["plated"]:
            yield item, "drill"


_SHAPE = struct.Struct("<dQ")


def cache_ports(board, path):
    """仅存于本轮任务目录。画布的浮点路径不能代替精确铜面。"""
    import shapely as sh

    with path.open("xb") as stream:
        for obj, key in _port_shapes(board):
            g = obj[key]
            data = g.wkb
            stream.write(_SHAPE.pack(sh.get_precision(g), len(data)))
            stream.write(data)
    board["ports_sha256"] = sha(path)


def port_review(board, path, config, contact):
    import shapely as sh

    from .preflight import check_ports

    # 临时副本只用于模型端口检查，不修改画布对象，也不写入会话。
    model = board.copy()
    for group in ("pads", "vias", "primitives", "islands"):
        model[group] = [item.copy() for item in board[group]]
    try:
        if sha(path) != board.get("ports_sha256"):
            raise ValueError("临时端口几何与当前板不匹配，请重新打开工程")
        with path.open("rb") as stream:
            for obj, key in _port_shapes(model):
                precision, length = _SHAPE.unpack(stream.read(_SHAPE.size))
                shape = sh.from_wkb(stream.read(length))
                obj[key] = (
                    sh.set_precision(shape, precision, mode="pointwise")
                    if precision
                    else shape
                )
    except (OSError, struct.error, sh.GEOSException, ValueError, OverflowError) as exc:
        return {
            "status": "NEEDS_REVIEW",
            "code": "PORT_CACHE",
            "message": f"无法复核端口几何 · {exc}",
            "location": board["uuid"],
        }
    return check_ports(model, config, contact)


def compact_board(board, root):
    """只缓存显示路径。精确几何始终由内核从工程构建。"""
    import shapely as sh
    from PySide6.QtCore import QDataStream, QFile, QIODevice, QPointF
    from PySide6.QtGui import QPainterPath, QPolygonF

    out = QFile(str(root))
    if not out.open(QIODevice.WriteOnly):
        raise OSError(out.errorString())
    stream = QDataStream(out)

    def path(g):
        q = QPainterPath()
        if g is not None:
            for poly in sh.get_parts(g):
                if poly.geom_type == "Polygon":
                    for ring in (poly.exterior, *poly.interiors):
                        q.addPolygon(QPolygonF([QPointF(x, y) for x, y in ring.coords]))
        stream << q

    path(board.pop("outline", None))
    for group in ("primitives", "islands", "cuts"):
        for item in board[group]:
            path(item.pop("geometry"))
            if "raw" in item:
                item["width_mm"] = item.pop("raw").get("width")
                if item["width_mm"] is not None:
                    item["width_mm"] *= 0.0254
            item.pop("centerline", None)
    out.close()
    for p in board["pads"] + board["vias"]:
        p.pop("drill", None)
    return {
        k: board[k]
        for k in (
            "uuid",
            "name",
            "board",
            "source",
            "edit_version",
            "input_sha256",
            "project_info",
            "ports_sha256",
            "open_review",
            "stages",
            "status",
            "review_status",
            "stack",
            "size_mm",
            "components",
            "pads",
            "vias",
            "primitives",
            "cuts",
            "islands",
            "nets",
            "shunts",
            "non_shunt_sensors",
            "counts",
            "blocked",
            "diagnostics",
            "pour_checks",
            "pour_proof",
            "layers",
            "links",
        )
        if k in board
    }


def load(s, root, validate_explicit_proof=False):
    from ..api import analyze, serialize
    from ..chains import candidate, identify

    p = entry(s["path"])
    proof = s.get("proof") or None
    read_started = time.perf_counter()
    print("读取工程文件并计算输入摘要 ·", p.name, flush=True)
    initial_stamp = fingerprint(p, proof, s.get("pcb", ""))
    print(f"文件读取与摘要核验完成 · {time.perf_counter() - read_started:.3f} s", flush=True)
    parse_started = time.perf_counter()
    print("解析与几何构建中", flush=True)
    data = analyze(
        p, pcb=s.get("pcb") if proof else None, pour_proof=proof, review_connectivity=True
    )
    print(f"解析与几何构建完成 · {time.perf_counter() - parse_started:.3f} s", flush=True)
    boards = data["pcbs"]
    if not boards:
        raise ValueError("没有可用的 PCB 文档，请检查工程清单")
    selector = s.get("pcb") or s.get("config", {}).get("pcb")
    matched = (
        [b for b in boards if selector in (b["uuid"], b["name"])]
        if selector
        else boards[:1]
    )
    if len(matched) != 1:
        raise ValueError("配置与当前板不匹配，请重新选择 PCB")
    selected = matched[0]
    if validate_explicit_proof and proof:
        bad = next(
            (d for d in selected["diagnostics"] if d.get("code") == "BAD_POUR_PROOF"),
            None,
        )
        if bad:
            raise CredentialRequired("proof", proof, bad["message"])
    s.update(path=str(p), pcb=selected["uuid"], name=data["project"]["name"])
    stamp_started = time.perf_counter()
    s["stamps"] = stamps(s)
    if (
        initial_stamp["files"] != data["project"]["files"]
        or data["project"]["files"] != s["stamps"][0]["files"]
    ):
        raise ValueError("解析期间工程已变化，请重新打开")
    print(f"输入摘要核验完成 · {time.perf_counter() - stamp_started:.3f} s", flush=True)
    if data["project"]["files"] != s["stamps"][0]["files"]:
        raise ValueError("解析期间工程已变化，请重新打开")
    if s.get("nets"):
        info = identify(dict(data, pcbs=[selected]), read(s.pop("nets")))
        s["identified"] = candidate(info)
    result = {"projectDiagnostics": data["project"]["diagnostics"], "boards": []}
    if not selected["blocked"] and selected["outline"] is not None:
        cache_ports(selected, root / "ports.bin")
    cache_started = time.perf_counter()
    print("生成显示缓存", flush=True)
    for i, b in enumerate(boards):
        result["boards"].append(compact_board(b, root / f"board{i}.bin"))
    if s.get("config"):
        s["source_summary"] = build_source_summary(
            selected, s.get("config"), state=s
        )
    (root / "boards.json").write_text(serialize(result), "utf8")
    print(f"显示缓存生成完成 · {time.perf_counter() - cache_started:.3f} s", flush=True)


def cache_diff(folder):
    """根据 CLI 导出的几何差集重建本地绘图缓存。"""
    from PySide6.QtCore import QDataStream, QFile, QIODevice

    from .canvas import GREEN, RED, geometry

    data = read(folder / "geometry_diff.json")
    f = QFile(str(folder / "diff.bin"))
    if not f.open(QIODevice.WriteOnly):
        raise OSError(f.errorString())
    stream = QDataStream(f)
    index = []

    def path(layer, kind, color, obj):
        index.append((layer, kind, color))
        stream << geometry(obj)

    for row in data["layers"]:
        for kind, color in (
            ("common", "#35516a"),
            ("added", "#22895a"),
            ("removed", "#a23751"),
        ):
            path(row["layer"], kind, color, row[kind])
    for change in data["changes"]:
        # Filled areas can be re-serialized without changing any physical copper.
        # Their actual area differences are already covered by added / removed.
        if change["type"] not in ("LINE", "ARC"):
            continue
        for side, color in (("before", RED), ("after", GREEN)):
            if obj := change.get(side):
                path(obj["layer"], side, color, obj["geometry"])
    f.close()
    write(folder / "diff-index.json", index)


def compute(kind, s, dirs, root):
    from ..dc.application import execute
    from .field import prepare

    cfg = dict(s["config"])
    if cfg.get("pcb") not in (s["pcb"], s["board_name"]):
        raise ValueError("配置 PCB 身份不符")
    if kind == "solve":
        opt = cfg.pop("optimization", {})
        label = s.get("contact", "主接触")
        if label != "主接触":
            from ..dc.optimization import variants

            cfg = dict(variants(cfg, opt))[label]
    if kind == "compare":
        if not s.get("after"):
            raise ValueError("请选择改板 .eprj3")
        entry(s["after"])
        rec = (
            Path(dirs["optimize"]) / "recommended.json"
            if "optimize" in dirs
            else Path(s.get("recommendation", ""))
        )
        if not rec.is_file():
            raise ValueError("请先优化或载入 recommended.json")
        if "optimize" in dirs:
            cfg = read(rec.parent / "config.json")
    config = root / "input.json"
    write(config, cfg)
    out = root / kind
    print(NAMES[kind], "·", cfg["pcb"], "·", cfg.get("steps_mm"), "mm", flush=True)
    # 在生成 JSON 和报告之前传入来源上下文。视图只裁剪场量，不再推断来源。
    context = {k: s[k] for k in ("source", "demo", "confirmed") if k in s}
    if kind == "solve":
        context["contact"] = label
        if "optimization" in s["config"]:
            context["planned_optimization"] = opt
    options = {"pour_proof": s.get("proof")}
    if kind == "compare":
        # 沿用 compare 的默认选择，按推荐文件中的 UUID 核对原板。
        options.update(
            revised=s["after"],
            recommendation=rec,
            revised_proof=s.get("after_proof"),
            probe_map=s.get("map"),
            channel=s.get("channel"),
            workers=s.get("workers", 1),
            refine_mm=s.get("refine"),
        )
    execution = execute(
        kind,
        path=s["path"],
        config=config,
        output=out,
        source_state=context,
        **options,
    )
    result = out / RESULT[kind]
    if execution["status"] == "rejected" or not result.is_file():
        error = execution.get("error")
        if not error and (out / "diagnostics.json").is_file():
            diagnostics = read(out / "diagnostics.json")
            error = diagnostics.get("error") or diagnostics
        if error and error.get("code"):
            raise ValueError(
                f"{error['code']} · {error.get('message')} {str(error)[:500]}"
            )
        raise ValueError("输入不完整，见求解日志")
    data = read(result)
    if data.get("status") == "rejected":
        err = data.get("error", {})
        raise ValueError(f"{err.get('code')} · {err.get('message')} {str(err)[:500]}")
    if kind == "solve":
        prepare(data, out)
    elif kind == "optimize":
        data.pop("view", None)
        for channel in data["channels"]:
            channel.pop("pair_order", None)
            channel.pop("pair_scores_ma", None)
    else:
        cache_diff(out)
        data["recommended"] = read(rec)["channels"]
    write(out / "view.json", data)
    s.setdefault("times", {})[kind] = datetime.now().isoformat(timespec="seconds")


def revalidate(s, root, target):
    """交付结果独立于会话。用户选择载入时再按工程打开流程核验。"""
    from ..proof import digest
    from ..revalidation import run_revalidation

    if not target:
        raise ValueError("请选择独立的复验输出父目录")
    parent = destination(s, target, session_file=False)
    source = entry(s["path"])
    if s.get("changed") or stamps(s) != s["stamps"]:
        raise ValueError("INPUT_CHANGED · 工程或凭据已变化，请重新打开")
    out = Path(tempfile.mkdtemp(prefix="KelvinScope-verify-", dir=parent))
    print("复验交付目录 ·", out, flush=True)
    proof = out / "pour-proof.json"
    copy_to = out / "project"
    result = run_revalidation(
        source, pcb=s["pcb"], copy_to=copy_to, output=proof,
        progress=lambda text: print(text, flush=True),
        cancelled=(root / "cancel").exists,
        expected_digest=digest(s["stamps"][0]["files"]),
    )
    if (
        result["status"] != "PASS" or result["pcb"] != s["pcb"]
        or result["source_input_sha256"] != digest(s["stamps"][0]["files"])
        or result["input_sha256"] == result["source_input_sha256"]
        or Path(result["path"]).resolve() != copy_to / source.name
        or Path(result["proof"]).resolve() != proof
        or not proof.is_file() or sha(proof) != result["proof_sha256"]
    ):
        raise ValueError("复验交付副本或凭据归属不符")
    return result


def files(dirs):
    for kind, folder in dirs.items():
        for p in Path(folder).rglob("*"):
            if p.is_file() and p.suffix in (".json", ".npz", ".csv", ".html", ".js"):
                yield kind + "/" + p.relative_to(folder).as_posix(), p


def copy_required(state):
    """迁移或结果失效后只允许新建文件，保留源会话及其历史结果。"""
    return any(state.get(k) for k in (
        "migration_pending", "changed", "stale", "result_review", "save_copy_required"
    ))


def save(s, dirs, target, root):
    target = destination(s, target)
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    absent_inputs = missing_inputs(s)
    current_stamps = None if absent_inputs else stamps(s)
    stale_inputs = bool(absent_inputs or s.get("changed")) or (
        "stamps" in s and current_stamps != s["stamps"]
    )
    if stale_inputs and (dirs or not s.get("changed")):
        raise ValueError("INPUT_CHANGED · 工程或凭据已变化，已取消保存。请复核后另存配置，原结果保留。")
    new_only = copy_required(s)
    if new_only and target.exists():
        raise ValueError(f"请另存为新文件，保留原会话与历史结果 · {target}")
    archive = root / "session.zip"
    with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=2) as z:
        manifest = {}
        state = dict(s)
        # 运行时摘要存入 session.2 的 provenance。source_summary 保持运行时字段名，
        # 这样旧调用方不会把摘要误当成结果文件。
        state["provenance"] = persistent_provenance(s)
        state.pop("source_summary", None)
        state.pop("migration_pending", None)
        state.pop("migrated_from", None)
        state.pop("save_copy_required", None)
        state["locations"] = input_locations(s, target)
        if stale_inputs:
            state["changed"] = True
        write(
            root / "session.json",
            {
                "format": SESSION_FORMAT,
                "software_version": __version__,
                "version": __version__,
                "state": state,
            },
        )
        for name, p in [("session.json", root / "session.json"), *files(dirs)]:
            z.write(p, name)
            manifest[name] = sha(p)
        z.writestr("sha256.json", json.dumps(manifest, ensure_ascii=False))
    temporary_dir = target.parent / f".{target.name}.{root.name}.save-tmp"
    temporary_dir.mkdir(mode=0o700)
    temporary = temporary_dir / target.name
    try:
        with archive.open("rb") as source, temporary.open("wb") as dest:
            shutil.copyfileobj(source, dest)
            dest.flush()
            os.fsync(dest.fileno())
        if current_stamps is not None and stamps(s) != current_stamps:
            raise ValueError("INPUT_CHANGED · 保存期间工程或凭据发生变化")
        if new_only:
            # 目标在选名后被创建时也必须拒绝替换。Windows rename 原生拒绝重名。
            if os.name == "nt":
                os.rename(temporary, target)
            else:
                os.link(temporary, target)
        else:
            os.replace(temporary, target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
            temporary_dir.rmdir()
        except OSError:
            # Cleanup trouble must not hide the save failure or report failure
            # after a successful atomic replacement.
            pass


def reopen(target, root, relocate=None):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        archive = zipfile.ZipFile(target)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError("分析项目文件损坏 · 不是有效 ZIP") from exc
    with archive as z:
        try:
            manifest = json.loads(z.read("sha256.json"))
            raw = z.read("session.json")
        except (KeyError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
            raise ValueError("分析项目清单损坏 · 缺少可读的 session.json 或 sha256.json") from exc
        if not isinstance(manifest, dict) or not isinstance(manifest.get("session.json"), str):
            raise TypeError("分析项目清单损坏 · session.json 摘要缺失")
        if any(not isinstance(name, str) or not isinstance(digest, str) for name, digest in manifest.items()):
            raise TypeError("分析项目清单损坏 · 文件名或摘要类型错误")
        if hashlib.sha256(raw).hexdigest() != manifest["session.json"]:
            raise ValueError("分析项目摘要损坏")
        try:
            meta = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("分析项目摘要损坏 · session.json 不是有效 JSON") from exc
        if not isinstance(meta, dict):
            raise TypeError("分析项目损坏 · session.json 顶层应为对象")
        format_version = meta.get("format", LEGACY_SESSION_FORMAT)
        if format_version not in (LEGACY_SESSION_FORMAT, SESSION_FORMAT):
            raise ValueError("不支持的分析文件格式 " + str(format_version))
        s = meta.get("state")
        if not isinstance(s, dict):
            raise TypeError("分析项目摘要损坏 · state 不是对象")
        if not isinstance(s.get("path"), str) or not s["path"].strip():
            raise ValueError("分析项目损坏 · session.json 的 state.path 缺失")
        if "config" in s and not isinstance(s["config"], dict):
            raise TypeError("分析项目损坏 · session.json 的 state.config 应为对象")
        names = z.namelist()
        if len(names) != len(set(names)) or set(names) != set(manifest) | {"sha256.json"}:
            raise ValueError("分析项目清单损坏 · ZIP 内容与 sha256.json 不一致或文件名重复")
        migrated = format_version == LEGACY_SESSION_FORMAT
        if migrated:
            # session.1 的来源在内存中重建，首次保存强制另存。
            old_summary = s.get("source_summary")
            s["provenance"] = (
                old_summary
                if isinstance(old_summary, dict)
                else {
                    "schema": SUMMARY_SCHEMA,
                    "parameters": [],
                    "status": "needs_rebuild",
                    "reason": "session.1 未保存来源记录，须根据当前工程和工况重建",
                }
            )
            s["migration_pending"] = True
            s["migrated_from"] = LEGACY_SESSION_FORMAT
        apply_relocation(s, relocate)
        apply_relocation(s, relocate_candidates(s, target))
        missing = missing_inputs(s)
        if missing:
            raise RelocationRequired(missing)
        saved_provenance = s.get("provenance")
        if (
            isinstance(saved_provenance, dict)
            and saved_provenance.get("config_sha256")
            and saved_provenance["config_sha256"] != config_digest(s.get("config"))
        ):
            # 配置和来源快照不一致时保留配置，但不复用旧结果。
            s["changed"] = True
        before = s.get("stamps")
        load(s, root, validate_explicit_proof=True)
        if s.get("source_summary"):
            s["provenance"] = persistent_provenance(s)
        dirs = {}
        if before != s["stamps"] or s.get("changed"):
            s.pop("ui", None)
            s["confirmed"] = False
            s["stale"] = True
            s["save_copy_required"] = True
            s.pop("changed", None)
            return s, dirs
        old_version = meta.get("software_version", meta.get("version", "0.0.0"))
        if old_version != __version__:
            s["stale"] = True
            s["save_copy_required"] = True
            s["result_review"] = True
            old_parts = str(old_version).split(".")
            current_parts = __version__.split(".")
            if old_parts[:2] != current_parts[:2]:
                s["confirmed"] = False
            return s, dirs
        if any(name.startswith("compare/") for name in manifest):
            after = entry(s["after"])
            from ..api import analyze

            revised = analyze(
                after,
                pcb=s.get("pcb"),
                pour_proof=s.get("after_proof") or None,
            )
            board = next(
                (b for b in revised["pcbs"] if b["uuid"] == s.get("pcb")), None
            )
            if board is None:
                raise ValueError("改版工程的 PCB 身份与已保存对比不符")
            after_proof = s.get("after_proof")
            if after_proof:
                bad = next(
                    (
                        d
                        for d in board["diagnostics"]
                        if d.get("code") == "BAD_POUR_PROOF"
                    ),
                    None,
                )
                if bad:
                    raise CredentialRequired("after_proof", after_proof, bad["message"])
        for name, digest in manifest.items():
            if name == "session.json":
                continue
            key = name.split("/")[0]
            dest = (root / name).resolve()
            if (
                key not in RESULT
                or not dest.is_relative_to(root / key)
                or ":" in name
                or "\\" in name
                or dest.suffix not in (".json", ".npz", ".html", ".csv", ".js")
            ):
                raise ValueError("非法分析文件路径 · " + name)
            dest.parent.mkdir(exist_ok=True, parents=True)
            try:
                with z.open(name) as i, dest.open("xb") as f:
                    shutil.copyfileobj(i, f)
            except (OSError, zipfile.BadZipFile) as exc:
                raise ValueError(f"分析文件损坏 · {name}") from exc
            if sha(dest) != digest:
                raise ValueError("分析结果摘要损坏 · " + name)
            dirs[key] = str(root / key)
    if "compare" in dirs:
        cache_diff(root / "compare")
    return s, dirs


def export(s, dirs, target, root):
    destination(s, target, session_file=False)
    target.mkdir()
    for name, p in files(dirs):
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dest)
    for png in root.glob("*.png"):
        shutil.copyfile(png, target / png.name)
    esc = lambda x: html.escape(str(x))
    page = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>KelvinScope · 分析记录</title><style>body{background:#0d1723;color:#deebf5;font:16px/1.6 Microsoft YaHei,sans-serif;max-width:1120px;margin:3em auto;padding:0 2em}a,h2{color:#51d6de}img{max-width:100%}pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>',
        f"<h1>KelvinScope {__version__}　{esc(s['name'])}</h1><p>PCB · {esc(s['board_name'])}　{esc(s['summary'])}</p><p>含私人设计信息，请谨慎分享。直流离散模型，材料与接触需核实。试引不代表实际布线或 DRC。网格稳定不证明实板精度。</p>",
    ]
    source_summary = s.get("source_summary")
    if not source_summary:
        for kind, folder in dirs.items():
            result_file = Path(folder) / RESULT.get(kind, "")
            if result_file.is_file():
                source_summary = read(result_file).get("source_summary")
                if source_summary:
                    break
    data = {
        "version": __version__,
        "session": dict(s, provenance=persistent_provenance(s)),
        "source_summary": source_summary,
    }
    with (target / "工况.csv").open("x", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "工况",
                "读数通道",
                "实际 A",
                "读数 A",
                "有符号误差 mA",
                "绝对误差 mA",
                "相对误差 %",
                "电压 V",
            ]
        )
        for kind in dirs:
            v = data[kind] = read(target / kind / RESULT[kind])
            recorded = (v.get("source_summary") or {}).get("parameters", [])
            if not recorded or any("applicable" not in row for row in recorded):
                page.append(
                    f"<p>{NAMES[kind]}来自历史会话。原报告保留了当时的数据，"
                    "本页按当前配置重建来源。如需核对本次计算的来源，请重新计算并导出。</p>"
                )
            doc = "dc.html" if kind == "solve" else "index.html"
            page.append(
                f'<h2><a href="{kind}/{doc}">{NAMES[kind]} · 打开交互报告</a></h2>{esc(s["times"][kind])}　{esc(v.get("status") or ("网格稳定" if v["stable"] else "需要复核"))}'
            )
            if kind == "optimize":
                page.append(
                    '<p><a href="optimize/recommended.json">推荐坐标与参数</a> · 仅用于局部试引</p>'
                )
            if kind == "compare":
                page.append(
                    '<p><a href="compare/comparison.csv">全部接触组及改板误差</a></p>'
                )
            if kind == "solve":
                last = v["levels"][-1]
                for i, c in enumerate(
                    last.get("cases", [{"readings": [last.get("sampling", {})]}])
                ):
                    for j, r in enumerate(c["readings"]):
                        name = v.get("order", ["单路"])[j]
                        if name.lstrip().startswith(("=", "-", "+", "@")):
                            name = "'" + name
                        error = r.get(
                            "error_ma", 1000 * r["error_a"] if "error_a" in r else None
                        )
                        pct = r.get(
                            "relative_error_pct",
                            100 * r["relative_error"]
                            if r.get("relative_error") is not None
                            else None,
                        )
                        w.writerow(
                            [
                                i + 1,
                                name,
                                r.get("actual_a", v["settings"].get("current_a")),
                                r.get("indicated_a"),
                                error,
                                abs(error) if error is not None else None,
                                pct,
                                r.get("measured_v", last.get("drop_v")),
                            ]
                        )
        if "solve" not in dirs:
            if "compare" in dirs:
                for row in data["compare"]["rows"]:
                    name = row["channel"]
                    if name.lstrip().startswith(("=", "-", "+", "@")):
                        name = "'" + name
                    w.writerow(
                        [
                            row["case"],
                            name,
                            row["actual_a"],
                            row["recalculated_a"],
                            row["recalculated_signed_ma"],
                            row["Er_ma"],
                            None,
                            None,
                        ]
                    )
            elif "optimize" in dirs:
                for name, ch in zip(
                    data["optimize"]["order"], data["optimize"]["channels"], strict=True
                ):
                    if name.lstrip().startswith(("=", "-", "+", "@")):
                        name = "'" + name
                    for row in ch["baseline"][0]["cases"]:
                        w.writerow(
                            [
                                row["case"],
                                name,
                                row["actual_a"],
                                row["indicated_a"],
                                row["error_ma"],
                                row["absolute_error_ma"],
                                row["relative_error_pct"],
                                row["measured_v"],
                            ]
                        )
    write(target / "analysis.json", data)
    page.append(source_html(source_summary))
    page.append(
        '<p><a href="analysis.json">完整分析数据</a>　<a href="工况.csv">工况与误差</a></p><img src="PCB.png">'
    )
    if (target / "compare.png").exists():
        page.append('<img src="compare.png">')
    for index, stamp in enumerate(s.get("stamps", [])):
        title = "原版" if index == 0 else "改版"
        page.append(f"<details><summary>{title}输入文件与 SHA-256</summary>")
        for name, checksum in stamp.get("files", {}).items():
            page.append(f"<p>{esc(name)}　<code>{esc(checksum)}</code></p>")
        if stamp.get("proof"):
            page.append(f"<p>覆铜凭据　<code>{esc(stamp['proof'])}</code></p>")
        page.append("</details>")
    if s.get("diagnostics"):
        page.append("<details><summary>诊断</summary>")
        for d in s["diagnostics"]:
            page.append(f"<p>{esc(d.get('code', ''))}　{esc(d.get('message', ''))}</p>")
        page.append("</details>")
    (target / "index.html").write_text("\n".join(page) + "</html>", "utf8")


def run(root):
    job = read(root / "job.json")
    s, kind, dirs = job["state"], job["kind"], job["dirs"]
    if kind == "probe":
        from ..revalidation import probe_eda_revalidation

        write(root / "done.json", {"probe": probe_eda_revalidation()})
        return
    if kind == "open":
        delivery = s.pop("verified_delivery", None)
        load(s, root, validate_explicit_proof=bool(delivery))
        if delivery:
            from ..proof import METHOD, digest

            b = read(root / "boards.json")["boards"][0]
            proof = b.get("pour_proof") or {}
            if (
                b["uuid"] != delivery["pcb"] or proof.get("method") != METHOD
                or proof.get("input_sha256") != delivery["input_sha256"]
                or digest(s["stamps"][0]["files"]) != delivery["input_sha256"]
                or proof.get("sha256") != delivery["proof_sha256"]
                or proof.get("sha256") != s["stamps"][0]["proof"]
            ):
                raise ValueError("已复验副本或凭据发生变化，请重新复核")
    elif kind == "restore":
        s, dirs = reopen(Path(job["target"]), root, s.get("relocate"))
    elif kind == "revalidate":
        delivery = revalidate(s, root, job["target"])
        write(root / "done.json", {"delivery": delivery})
        return
    else:
        if s.get("changed") and kind in RESULT:
            raise ValueError("INPUT_CHANGED · 请先重新打开 PCB")
        if kind == "compare":
            current = stamps(s)
            if current[0] != s["stamps"][0]:
                raise ValueError("INPUT_CHANGED · 原版工程或凭据已变化")
            s["stamps"] = current
        if kind != "save" and stamps(s) != s["stamps"]:
            raise ValueError("INPUT_CHANGED · 工程或覆铜凭据已变化，请重新打开")
        if kind in RESULT:
            compute(kind, s, dirs, root)
            dirs[kind] = str(root / kind)
        else:
            (save if kind == "save" else export)(s, dirs, Path(job["target"]), root)
    if kind not in ("save", "restore") and stamps(s) != s["stamps"]:
        raise ValueError("INPUT_CHANGED · 执行期间工程发生变化，请重新打开")
    write(root / "done.json", {"state": s, "dirs": dirs})


if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        run(Path(sys.argv[1]).resolve())
    except Exception as exc:
        logging.getLogger(__name__).exception("运行失败")
        error = {"error": str(exc)}
        if isinstance(exc, RelocationRequired):
            error["relocation"] = exc.items
        write(Path(sys.argv[1]) / "error.json", error)
        sys.exit(1)
