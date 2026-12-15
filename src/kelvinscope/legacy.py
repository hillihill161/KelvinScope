"""通过本机嘉立创 CLI 只读导入 .eprj2，在内存中解析官方工程快照。"""

import base64
import io
import json
import os
import shutil
import subprocess
import tempfile
import warnings
import zipfile
from contextlib import contextmanager
from hashlib import file_digest, sha256
from importlib.util import find_spec
from pathlib import Path

from .parser import issue, loads, number, read_stream, string


def require(ok, message):
    if not ok:
        raise ValueError(message)


def executable():
    name = os.environ.get("KELVINSCOPE_EDA_CLI")
    path = (
        shutil.which(name)
        if name
        else shutil.which("lceda-pro") or shutil.which("easyeda-pro")
    )
    require(
        path,
        "未找到嘉立创专业版 CLI，请安装并启动客户端，或设置 KELVINSCOPE_EDA_CLI 为可执行文件路径",
    )
    return str(Path(path).resolve(strict=True))


def call(exe, *args):
    action = args[0]
    try:
        proc = subprocess.run(
            [exe, *args],
            capture_output=True,
            timeout=155 if action == "invoke" else 40,
            check=False,
        )
        result = loads(proc.stdout.decode("utf-8-sig"))
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"EDA CLI {action} 超时，请检查客户端状态") from exc
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"EDA CLI {action} 无有效响应，请检查客户端版本及连接"
        ) from exc
    require(isinstance(result, dict), f"EDA CLI {action} 响应格式错误")
    if proc.returncode or result.get("ok") is not True or "value" not in result:
        err = result.get("error", {})
        detail = err.get("message") if isinstance(err, dict) else str(err)
        raise ValueError(
            f"EDA CLI {action} 失败 · {str(detail or '请检查客户端及本地工程权限')[:350]}"
        )
    return result["value"]


@contextmanager
def editor_session(exe, copy):
    def active():
        return {
            r["sessionId"]: r
            for r in call(exe, "session", "list")
            if r["status"] != "closed"
        }

    busy = active()
    sid = None
    try:
        try:
            opened = call(exe, "open", "--path", copy.as_posix(), "--headless", "true")
            new = opened["sessionId"]
        except (ValueError, KeyError, TypeError):
            # open 可能在 CLI 超时后已生效。只回查本次唯一副本，绝不重发 open。
            owned = [
                k
                for k, r in active().items()
                if k not in busy
                and r.get("origin") == "cli"
                and r.get("headless") is True
                and r.get("path")
                and Path(r["path"]).resolve() == copy
            ]
            if len(owned) == 1:
                sid = owned[0]
            raise
        info = active().get(new)
        require(
            new
            and new not in busy
            and info
            and info.get("origin") == "cli"
            and info.get("headless") is True,
            "未取得独立的 EDA 隐藏会话",
        )
        require(
            info.get("path") and Path(info["path"]).resolve() == copy,
            "EDA 会话路径与临时副本不符",
        )
        sid = new
        yield str(sid)
    finally:
        current = active().get(sid) if sid is not None else None
        if current:
            require(
                current.get("origin") == "cli"
                and current.get("headless") is True
                and current.get("path")
                and Path(current["path"]).resolve() == copy,
                "EDA 会话目标已改变，保留现场",
            )
            closed = call(exe, "session", "close", "--session", str(sid), "--destroy")
            require(closed.get("status") == "closed", "未能关闭本次 EDA 临时会话")


def checksum(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def stable_digest(entry):
    # SQLite 正在写入时不能仅复制主文件，避免读到不完整事务。
    for suffix in ("-wal", "-journal"):
        sidecar = entry.with_name(entry.name + suffix)
        require(
            not sidecar.exists() or not sidecar.stat().st_size,
            "工程有未合并的数据库事务，请先保存并关闭 .eprj2 后重试",
        )
    return checksum(entry)


def verify_copy(exe, sid, copy, doc, log):
    """在已核对身份的副本里复验各版本的缓存。原始读数已在重铺前采集。"""
    if find_spec("gerbonara") is None:
        issue(
            log,
            "NO_LEGACY_CAM",
            "未安装 Gerbonara，无法核对单文件工程覆铜。请安装 legacy 可选依赖",
            doc.src,
        )
        return
    args = {
        "path": copy.as_posix(),
        "uuid": doc.id,
        "ids": [p.id for p in doc.active("POUR")],
    }
    try:
        evidence = call(
            exe,
            "invoke",
            "--session",
            sid,
            "--timeout",
            "135000",
            "--code-file",
            str(Path(__file__).with_name("legacy_verify.js").resolve()),
            "--args",
            json.dumps(args),
        )
        require(evidence["uuid"] == doc.id, "回读 PCB 不匹配")
        live, errors = {}, []
        read_stream(evidence.pop("source").encode("utf8"), "editor.epcb2", live, errors)
        active = live["PCB", doc.id]
        require(not errors and not active.deleted, "编辑器源码不完整")
        evidence["active"] = active
        doc.legacy_evidence = evidence
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        issue(log, "LEGACY_CAPTURE", f"副本实铜复验失败 · {exc}", doc.src)


def capture(entry, digest):
    exe = executable()
    doctor = call(exe, "doctor")
    require(
        doctor.get("connected") is True and doctor.get("versionMatch") is True,
        "请启动与 CLI 版本匹配的嘉立创专业版客户端",
    )
    mode = call(exe, "mode", "query")["mode"]
    require(
        mode in ("HALF_OFFLINE", "OFFLINE"),
        ".eprj2 仅读取本地或半离线模式的副本，请检查 EDA 模式",
    )
    temp = tempfile.TemporaryDirectory(
        prefix="kelvinscope-", ignore_cleanup_errors=True
    )
    try:
        with temp as folder:
            copy = Path(folder).resolve() / "source.eprj2"
            shutil.copyfile(entry, copy)
            require(
                checksum(copy) == digest == stable_digest(entry),
                "复制时工程已变化，请保存关闭后重试",
            )
            with editor_session(exe, copy) as sid:
                result = call(
                    exe,
                    "invoke",
                    "--session",
                    sid,
                    "--timeout",
                    "135000",
                    "--code-file",
                    str(Path(__file__).with_suffix(".js").resolve()),
                    "--args",
                    json.dumps({"path": copy.as_posix()}),
                )
                require(
                    isinstance(result, dict) and result.get("payload"),
                    "EDA 未返回工程快照",
                )
                data = snapshot(result.pop("payload"))
                source = entry.name + "!/snapshot.epru"
                docs, log = {}, []
                read_stream(data, source, docs, log)
                require(docs, "导出中没有可读的 DOCHEAD 文档")
                profile = catalog(docs, result)
                for board in result["boards"]:
                    uid = board["uuid"]
                    doc = docs["PCB", uid]
                    if (
                        result["version"] == "4.1.126"
                        and doc.active("POUR")
                        and board["poured"]
                    ):
                        verify_copy(exe, sid, copy, doc, log)
            require(digest == stable_digest(entry), "读取期间原工程已变化，结果无效")
            return (
                result,
                docs,
                log,
                profile,
                {
                    "client": doctor["bridgeVersion"],
                    "mode": mode,
                    "editor": result["version"],
                    "source": source,
                    "sha256": sha256(data).hexdigest(),
                },
            )
    finally:
        # 某些 Windows 客户端在 session close 后仍持有 SQLite 句柄。
        if Path(temp.name).exists():
            warnings.warn(
                f"EDA 仍可能占用临时工程副本，未完全清理 {temp.name}",
                RuntimeWarning,
                stacklevel=2,
            )


def snapshot(payload):
    """只读取一个 EPRU 文档流，不释放压缩包内的路径、图片等文件。"""
    raw = base64.b64decode(payload, validate=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = [
            m
            for m in archive.infolist()
            if m.filename.lower().endswith(".epru") and not m.is_dir()
        ]
        require(len(members) == 1, "官方导出应包含唯一 .epru 文档流")
        member = members[0]
        require(0 < member.file_size <= 256 * 1024 * 1024, "文档流为空或超过 256 MiB")
        require(not member.flag_bits & 1, "无法读取加密的文档流")
        return archive.read(member)


def catalog(docs, result):
    profile = {}
    for kind, key in (
        ("BOARD", "boards"),
        ("SCH", "schematics"),
        ("SCH_PAGE", "sheets"),
        ("PCB", "pcbs"),
        ("PANEL", "panels"),
    ):
        group = profile[key] = {}
        for (t, uid), doc in docs.items():
            if t != kind or doc.deleted:
                continue
            meta = doc.one("META")
            item = group[uid] = {"uuid": uid, "title": meta.get("title") or uid}
            if kind in ("PCB", "SCH") and meta.get("board"):
                item["board"] = string(meta["board"])
            if kind == "SCH_PAGE":
                item["schematic_uuid"] = string(meta["schematic"])
    for key, ids in (
        ("pcbs", [b["uuid"] for b in result["boards"]]),
        ("schematics", result["schematics"]),
        ("sheets", [s["uuid"] for s in result["pages"]]),
    ):
        require(
            len(ids) == len(profile[key]) and set(ids) == profile[key].keys(),
            f"文档流与当前工程树不一致 · {key}",
        )
    for sheet in result["pages"]:
        require(
            profile["sheets"][sheet["uuid"]]["schematic_uuid"] == sheet["schematic"],
            "图页所属原理图不符",
        )
    return profile


def read_legacy(entry):
    try:
        with entry.open("rb") as f:
            require(
                f.read(16) == b"SQLite format 3\x00", "不是有效的 .eprj2 单文件工程"
            )
        digest = stable_digest(entry)
        result, docs, log, profile, meta = capture(entry, digest)
        issue(
            log,
            "EDA_IMPORT",
            f"通过 EDA {meta['editor']} 在副本读取 .eprj2，行号指向导出文档流",
            {"file": entry.name},
            "info",
        )
        for board in result["boards"]:
            doc = docs["PCB", board["uuid"]]
            for key, kind in (("components", "COMPONENT"), ("pours", "POUR")):
                ids = board[key]
                if len(ids) != len(set(ids)) or set(ids) != {
                    r.id for r in doc.active(kind)
                }:
                    issue(
                        log,
                        "EDITOR_MISMATCH",
                        f"导出和编辑器的 {kind} 列表不一致",
                        doc.src,
                    )
            require(
                type(board["drc"]) is bool
                and isinstance(board["pins"], list)
                and type(board["poured"]) is int,
                "编辑器 PCB 读数不完整",
            )
            seen = set()
            for pin in board["pins"]:
                for field in ("id", "component", "num", "net"):
                    string(pin[field])
                identity = pin["component"], pin["id"]
                require(
                    identity not in seen
                    and pin["id"]
                    and pin["component"] in board["components"],
                    "编辑器焊盘重复或归属不明",
                )
                seen.add(identity)
                x, y = pin["xy_mil"]
                number(x)
                number(y)
            if board["poured"] != len(board["pours"]):
                issue(log, "EDITOR_MISMATCH", "编辑器覆铜边界与已铺区数量不同", doc.src)
            if not board["drc"]:
                summary = "、".join(
                    f"{e['name']} × {e['count']}" for e in board["errors"]
                )
                issue(
                    log, "EDITOR_DRC", f"工程副本未通过编辑器 DRC · {summary}", doc.src
                )
            doc.editor = board
        info = {
            "format": "eprj2",
            "name": entry.stem,
            "profile": profile,
            "conversion": meta,
        }
        return info, docs, {entry.name: digest}, log
    except (
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        zipfile.BadZipFile,
        NotImplementedError,
        RecursionError,
    ) as exc:
        raise ValueError(f".eprj2 读取失败，客户端响应或工程快照异常 · {exc}") from exc


def reconcile_pins(board):
    """编辑器返回实例 ID + 局部 ID。保留未建模的引脚供定位，不用其中心点生成铜。"""
    editor = board["editor"]
    parsed = {
        (p["component"], p["component"] + p["source"]["id"]): p
        for p in board["pads"]
        if p["component"]
    }
    missing, conflicts = [], []
    for pin in editor["pins"]:
        pad = parsed.pop((pin["component"], pin["id"]), None)
        if pad is None:
            missing.append(pin["id"])
        elif (pad["num"], pad["net"]) != (pin["num"], pin["net"]):
            conflicts.append(pin["id"])
    editor["unmodeled"] = missing
    if missing or conflicts or parsed:
        issue(
            board["diagnostics"],
            "EDITOR_PADS",
            f"编辑器器件焊盘 {len(editor['pins'])} 个，其中 {len(missing)} 个缺少可用几何，"
            f"{len(conflicts)} 个编号或网络不同，另有 {len(parsed)} 个解析焊盘无法核对",
            board["source"],
            conflicts=conflicts,
            unmatched=[p["id"] for p in parsed.values()],
        )
