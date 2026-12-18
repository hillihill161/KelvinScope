"""独立进程、逐样本检查点、资源护栏及保留历史的断点续跑。"""

import hashlib
import json
import math
import multiprocessing as mp
import os
import signal
import threading
import time
import traceback
import uuid
from datetime import UTC, datetime
from pathlib import Path

from .. import __version__
from ..parser import project_entry
from ..proof import digest
from . import read, save

DEFAULT_LARGE_PCB_MIB = 20.0
DEFAULT_LARGE_PCB_RECORDS = 50000


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def memory_stats(handle=None):
    """Windows 进程工作集、峰值工作集与提交内存；其他平台从子进程读 rusage。"""
    if os.name == "nt":
        import ctypes as c
        from ctypes import wintypes as w

        class Memory(c.Structure):
            _fields_ = [
                ("cb", w.DWORD),
                ("faults", w.DWORD),
                ("peak", c.c_size_t),
                ("ws", c.c_size_t),
                ("qpp", c.c_size_t),
                ("qp", c.c_size_t),
                ("qpn", c.c_size_t),
                ("qn", c.c_size_t),
                ("commit", c.c_size_t),
                ("peak_commit", c.c_size_t),
            ]

        m = Memory()
        m.cb = c.sizeof(m)
        if c.windll.psapi.GetProcessMemoryInfo(
            w.HANDLE(handle if handle is not None else -1), c.byref(m), m.cb
        ):
            return {
                "ws_bytes": int(m.ws),
                "peak_bytes": int(m.peak),
                "commit_bytes": int(m.commit),
                "peak_commit_bytes": int(m.peak_commit),
            }
    elif handle is None:
        import resource
        import sys

        peak_bytes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (
            1 if sys.platform == "darwin" else 1024
        )
        return {
            "ws_bytes": None,
            "peak_bytes": int(peak_bytes),
            "commit_bytes": None,
            "peak_commit_bytes": None,
        }
    return None


def peak(handle=None):
    """Windows 进程高水位。其他平台从子进程读 rusage。"""
    stats = memory_stats(handle)
    return stats["peak_bytes"] if stats else None


def probe_pcb_scale(path):
    """只读探测 .eprj3 工程的 PCB 文档体积与记录规模，用于大板调度护栏。"""
    try:
        entry = project_entry(path)
    except (OSError, ValueError):
        return None
    if entry.suffix.lower() != ".eprj3":
        return None
    root = entry.parent
    pcb_dir = root / "pcb"
    if not pcb_dir.is_dir():
        return {"pcb_files": 0, "pcb_bytes": 0, "pcb_mib": 0.0, "pcb_records": 0}
    files = 0
    total_bytes = 0
    total_records = 0
    try:
        for p in sorted(pcb_dir.rglob("*.epcb2")):
            if not p.is_file() or not p.resolve().is_relative_to(root):
                continue
            files += 1
            total_bytes += p.stat().st_size
            with p.open("rb") as f:
                for line in f:
                    if line.strip():
                        total_records += 1
    except OSError:
        return None
    return {
        "pcb_files": files,
        "pcb_bytes": total_bytes,
        "pcb_mib": round(total_bytes / 2**20, 4),
        "pcb_records": total_records,
    }


def serial_reason(scale, args):
    if not scale or getattr(args, "workers", 1) <= 1:
        return None
    mib_limit = getattr(args, "large_pcb_mib", DEFAULT_LARGE_PCB_MIB)
    rec_limit = getattr(args, "large_pcb_records", DEFAULT_LARGE_PCB_RECORDS)
    reasons = []
    if mib_limit and scale["pcb_mib"] >= mib_limit:
        reasons.append(f"PCB 体积 {scale['pcb_mib']:.2f} MiB >= {mib_limit:g} MiB")
    if rec_limit and scale["pcb_records"] >= rec_limit:
        reasons.append(f"PCB 记录 {scale['pcb_records']} >= {rec_limit}")
    return "，".join(reasons) if reasons else None


def plan(a):
    if not math.isfinite(a.timeout) or a.timeout <= 0:
        raise ValueError("超时必须为有限正数")
    max_mem = getattr(a, "max_memory_mib", None)
    if max_mem is not None and (not math.isfinite(max_mem) or max_mem <= 0):
        raise ValueError("内存告警阈值必须为有限正数")
    large_mib = getattr(a, "large_pcb_mib", DEFAULT_LARGE_PCB_MIB)
    if not math.isfinite(large_mib) or large_mib < 0:
        raise ValueError("大板体积阈值必须为非负有限数")
    large_rec = getattr(a, "large_pcb_records", DEFAULT_LARGE_PCB_RECORDS)
    if large_rec < 0:
        raise ValueError("大板记录阈值必须为非负整数")
    doc = read(a.manifest)
    if not isinstance(doc, dict) or not isinstance(doc.get("samples"), list):
        raise TypeError("需要 samples 数组")
    seen = set()
    selected = []
    out = a.output.resolve()
    evidence = read(a.evidence) if a.evidence else {}
    if not isinstance(evidence, dict):
        raise TypeError("凭据索引须按样本编号组织")
    for r in doc["samples"]:
        if not isinstance(r, dict):
            raise TypeError("样本记录须为对象")
        sid = r.get("sample_id")
        if not isinstance(sid, str) or not sid.strip() or sid in seen:
            raise ValueError("样本编号为空或重复")
        seen.add(sid)
        rel = r.get("entry_relative_path") or r.get("local_relative_path")
        if not isinstance(rel, str) or not rel:
            raise ValueError(f"{sid} 缺少工程路径")
        path = (a.manifest.resolve().parent / rel).resolve()
        root = (
            path.parent
            if path.suffix.lower() in (".eprj3", ".eprj2", ".eprj")
            else path
        )
        if out.is_relative_to(root):
            raise ValueError("输出目录必须位于所有输入工程之外")
        if (
            r.get("split") != "development"
            or a.sample
            and sid not in a.sample
            or a.category
            and r.get("category") not in a.category
        ):
            continue
        if not isinstance(evidence.get(sid, {}), dict):
            raise TypeError("每个工程的外部证据须按 PCB UUID 组织")
        refs = {}
        for pcb, items in evidence.get(sid, {}).items():
            if not isinstance(items, dict):
                raise TypeError("板证据须为文件路径表")
            refs[pcb] = {}
            for key, ref in items.items():
                if key not in ("netlist", "proof", "label", "case") or not isinstance(
                    ref, str
                ):
                    raise ValueError(
                        "凭据项仅接受 netlist、proof、label、case 文件路径"
                    )
                refs[pcb][key] = str((a.evidence.resolve().parent / ref).resolve())
        selected.append((r, path, root, refs))
    if a.sample and set(a.sample) - {row[0]["sample_id"] for row in selected}:
        raise ValueError("所选编号不在 development 筛选范围")
    return selected


def fingerprint(root, refs):
    files = {}
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if not p.resolve().is_relative_to(root):
                raise ValueError("工程外引用 " + str(p))
            if p.is_file():
                files[p.relative_to(root).as_posix()] = sha(p)
    side = {
        p: sha(Path(p)) if Path(p).is_file() else None
        for row in refs.values()
        for p in row.values()
    }
    return files, side


def init(row, args):
    params = {
        "stage": args.stage,
        "workers": args.workers,
        "timeout": args.timeout,
    }
    max_mem = getattr(args, "max_memory_mib", None)
    if max_mem is not None:
        params["max_memory_mib"] = max_mem
    return {
        "sample_id": row["sample_id"],
        "name": row.get("project_name", ""),
        "category": row.get("category", "未分类"),
        "split": "development",
        "version": __version__,
        "parameters": params,
        "stage": "A",
        "substage": None,
        "status": "NOT_RUN",
        "A": "NOT_RUN",
        "pcbs": [],
        "diagnostics": [],
        "seconds": None,
        "peak_bytes": None,
        "temp_bytes": None,
        "expected_pcbs": row.get("pcb_uuids", []),
        "input_sha256": None,
    }


def fail(item, state, code, message):
    item["status"] = state
    step = item["stage"]
    sub = item.get("substage")
    text = f"[{step}/{sub}] {message}" if sub else message
    diag = {"code": code, "message": text, "level": "error", "stage": step}
    if sub:
        diag["substage"] = sub
    item["diagnostics"].append(diag)
    if step == "A":
        item["A"] = state
    elif item.get("pcbs") and item.get("active") is not None:
        board = item["pcbs"][item["active"]]
        board["stages"][step] = state
        board["diagnostics"].append(diag)


def worker(path, refs, item, folder):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    # 固定使用显式凭据，开发机个人缓存不参与批量结果。
    os.environ["LOCALAPPDATA"] = str(folder / "tmp")
    os.environ["TMP"] = os.environ["TEMP"] = os.environ["TMPDIR"] = str(folder / "tmp")

    def checkpoint():
        stats = memory_stats()
        if stats:
            item["peak_bytes"] = stats["peak_bytes"]
            if stats["commit_bytes"] is not None:
                item["commit_bytes"] = stats["commit_bytes"]
            if stats["peak_commit_bytes"] is not None:
                item["peak_commit_bytes"] = stats["peak_commit_bytes"]
        limit = item.get("parameters", {}).get("max_memory_mib")
        if limit is not None and item.get("peak_bytes") is not None:
            item["memory_exceeded"] = (item["peak_bytes"] / 2**20) > limit
        save(folder / "progress.json", item)

    try:
        from .stages import evaluate

        evaluate(path, refs, item, folder, checkpoint)
    except Exception:  # noqa: BLE001 -- 子进程边界，原异常完整写入 ERROR
        fail(item, "ERROR", "EXCEPTION", traceback.format_exc())
    checkpoint()


def launch(job, args, folder, scheduling=None):
    row, path, root, refs = job
    item = init(row, args)
    index = folder / ("id-" + digest(row["sample_id"]) + ".json")
    try:
        files, extra = fingerprint(root, refs)
    except (OSError, ValueError) as e:
        fail(item, "BLOCKED", "READ_ERROR", str(e))
        return item
    item.update(files=files, input_sha256=digest(files), evidence_sha256=extra)
    key = digest([row, str(path), files, refs, extra, __version__, item["parameters"]])
    if args.resume and index.is_file():
        previous = read(index)
        if uuid.UUID(previous["run"]).hex != previous["run"]:
            raise ValueError("无效的运行记录")
        dest = folder / previous["run"]
        if (
            previous["key"] == key
            and (dest / "result.json").is_file()
            and sha(dest / "result.json") == previous["sha256"]
        ):
            old = read(dest / "result.json")
            if (
                old["status"] not in ("ERROR", "TIMEOUT", "NOT_RUN")
                and old.get("unchanged")
                and all(
                    (dest / n).is_file() and sha(dest / n) == v
                    for n, v in old["artifacts"].items()
                )
            ):
                return old
        item["previous"] = previous["run"]
        item["changed"] = previous.get("input_sha256") != item["input_sha256"]
    if scheduling is not None:
        item["scheduling"] = scheduling
        if scheduling.get("downgraded"):
            item["diagnostics"].append(
                {
                    "code": "CONCURRENCY_DOWNGRADED",
                    "level": "info",
                    "stage": "A",
                    "message": (
                        f"大板自动降并发（workers {scheduling['requested_workers']} -> 1）："
                        f"{scheduling['reason']}"
                    ),
                    "pcb_mib": scheduling["pcb_mib"],
                    "pcb_records": scheduling["pcb_records"],
                }
            )
    dest = folder / uuid.uuid4().hex
    (dest / "tmp").mkdir(parents=True)
    item["detail"] = dest.name + "/result.json"
    process = mp.get_context("spawn").Process(
        target=worker, args=(path, refs, item, dest)
    )
    start = time.monotonic()
    process.start()
    return (item, process, start, dest, index, key, root, refs)


def _apply_memory_guardrail(item):
    limit = item.get("parameters", {}).get("max_memory_mib")
    peak_bytes = item.get("peak_bytes")
    if limit is None or peak_bytes is None:
        return
    peak_mib = round(peak_bytes / 2**20, 2)
    if peak_mib <= limit:
        return
    item["memory_pressure"] = {"peak_mib": peak_mib, "limit_mib": limit}
    diag = {
        "code": "MEMORY_PRESSURE",
        "level": "warning",
        "stage": item["stage"],
        "message": f"单工程峰值工作集 {peak_mib:.2f} MiB 超过告警阈值 {limit:g} MiB",
        "peak_mib": peak_mib,
        "limit_mib": limit,
    }
    if item.get("substage"):
        diag["substage"] = item["substage"]
    item["diagnostics"].append(diag)
    if item["status"] == "PASS":
        item["status"] = "WARN"


def finish(task, reason=None):
    item, p, start, dest, index, key, root, refs = task
    if reason and p.is_alive():
        p.terminate()
        p.join(2)
        if p.is_alive():
            p.kill()
    p.join()
    elapsed = time.monotonic() - start
    stats = memory_stats(p.sentinel)
    code = p.exitcode
    p.close()
    if (dest / "progress.json").is_file():
        item = read(dest / "progress.json")
    if reason == "cancel":
        fail(item, "NOT_RUN", "CANCELLED", "任务已取消，可续跑")
    elif reason == "timeout":
        fail(item, "TIMEOUT", "TIMEOUT", "超过单工程时限，保留已完成阶段")
    elif code or item["status"] == "NOT_RUN":
        fail(item, "ERROR", "WORKER_EXIT", f"子进程异常退出 {code}")
    peak_bytes = (stats["peak_bytes"] if stats else None) or item["peak_bytes"]
    updates = {
        "seconds": round(elapsed, 4),
        "peak_bytes": peak_bytes,
        "temp_bytes": sum(
            f.stat().st_size for f in (dest / "tmp").rglob("*") if f.is_file()
        ),
        "exit_code": code,
    }
    if stats and stats["peak_commit_bytes"] is not None:
        updates["peak_commit_bytes"] = stats["peak_commit_bytes"]
    item.update(updates)
    _apply_memory_guardrail(item)
    try:
        item["unchanged"] = fingerprint(root, refs) == (
            item["files"],
            item["evidence_sha256"],
        )
    except (OSError, ValueError):
        item["unchanged"] = False
    if not item["unchanged"]:
        item["diagnostics"].append(
            {
                "level": "error",
                "code": "INPUT_CHANGED",
                "message": "分析期间输入变化，本次结果作废",
            }
        )
        if item["status"] not in ("ERROR", "TIMEOUT", "NOT_RUN"):
            item["status"] = "BLOCKED"
        for board in item["pcbs"]:
            board.pop("numeric", None)
            if board["stages"]["E"] in ("PASS", "WARN", "NEEDS_REVIEW"):
                board["stages"]["E"] = "BLOCKED"
    item["artifacts"] = {
        x.name: sha(x) for x in dest.glob("*.json") if x.name != "progress.json"
    }
    save(dest / "result.json", item)
    save(
        index,
        {
            "key": key,
            "run": dest.name,
            "input_sha256": item["input_sha256"],
            "sha256": sha(dest / "result.json"),
        },
    )
    return item


def run(a):
    from .report import report

    jobs = plan(a)
    out = a.output.resolve()
    base = read(a.baseline) if a.baseline else None
    marker = out / "batch.json"
    if a.resume:
        if not marker.is_file() or read(marker).get("manifest") != str(
            a.manifest.resolve()
        ):
            raise ValueError("仅能续跑同一清单的批量输出目录")
        if any(
            x.is_symlink() or getattr(x, "is_junction", lambda: False)()
            for x in out.rglob("*")
        ):
            raise ValueError("续跑目录含链接")
    elif out.exists() and any(out.iterdir()):
        raise ValueError("请使用空目录或 --resume")
    out.mkdir(parents=True, exist_ok=True)
    if not marker.exists():
        save(
            marker,
            {
                "manifest": str(a.manifest.resolve()),
                "created": datetime.now(UTC).isoformat(),
            },
        )
    scales = [probe_pcb_scale(j[1]) for j in jobs] if a.workers > 1 else [None] * len(jobs)
    serial_reasons = [serial_reason(s, a) for s in scales]
    rows = [init(j[0], a) for j in jobs]
    active = {}
    pos = 0
    cancelled = False

    def record(i, item):
        rows[i] = item
        event = {
            "time": datetime.now(UTC).isoformat(),
            "id": item["sample_id"],
            "status": item["status"],
            "path": item.get("detail"),
            "seconds": item["seconds"],
        }
        if item.get("substage"):
            event["substage"] = item["substage"]
        if item.get("scheduling", {}).get("downgraded"):
            event["downgraded"] = True
        if item.get("memory_pressure"):
            event["memory_pressure"] = item["memory_pressure"]
        with (out / "events.jsonl").open("a", encoding="utf8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        print(item["sample_id"], item["status"], item["seconds"], flush=True)

    def interrupt(*_):
        nonlocal cancelled
        cancelled = True

    # 不在 spawn 或原子落盘过程中抛出 KeyboardInterrupt，保证能回收全部已启动进程。
    handler = None
    if threading.current_thread() is threading.main_thread():
        handler = signal.signal(signal.SIGINT, interrupt)
    try:
        while active or pos < len(jobs):
            if cancelled or (a.cancel_file and a.cancel_file.exists()):
                cancelled = True
                break
            serial_running = any(is_ser for _, is_ser in active.values())
            if pos < len(jobs) and not serial_running:
                next_reason = serial_reasons[pos]
                can_launch = (not active) if next_reason else (len(active) < a.workers)
                if can_launch:
                    scheduling = None
                    if next_reason:
                        sc = scales[pos]
                        scheduling = {
                            "requested_workers": a.workers,
                            "effective_workers": 1,
                            "downgraded": True,
                            "reason": next_reason,
                            "pcb_mib": sc["pcb_mib"],
                            "pcb_records": sc["pcb_records"],
                            "pcb_files": sc["pcb_files"],
                        }
                    task = launch(jobs[pos], a, out, scheduling=scheduling)
                    if isinstance(task, dict):
                        record(pos, task)
                    else:
                        if next_reason:
                            sid = jobs[pos][0]["sample_id"]
                            print(
                                f"{sid} SERIAL_DOWNGRADE workers={a.workers}->1 {next_reason}",
                                flush=True,
                            )
                        active[pos] = (task, bool(next_reason))
                    pos += 1
            for i, (t, _) in list(active.items()):
                expired = time.monotonic() - t[2] >= a.timeout
                if expired or not t[1].is_alive():
                    active.pop(i)
                    record(i, finish(t, "timeout" if expired else None))
            waiting_for_drain = (
                pos < len(jobs)
                and bool(serial_reasons[pos])
                and bool(active)
            )
            serial_running = any(is_ser for _, is_ser in active.values())
            if active and (
                serial_running
                or waiting_for_drain
                or len(active) >= a.workers
                or pos == len(jobs)
            ):
                time.sleep(0.04)
    except KeyboardInterrupt:
        cancelled = True
    finally:
        try:
            for i, (t, _) in active.items():
                record(i, finish(t, "cancel"))
        finally:
            if handler is not None:
                signal.signal(signal.SIGINT, handler)
    report(out, rows, base, cancelled)
    return (
        130
        if cancelled
        else int(any(x["status"] in ("ERROR", "TIMEOUT") for x in rows))
    )
