"""独立进程、逐样本检查点及保留历史的断点续跑。"""

import hashlib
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
from ..proof import digest
from . import read, save


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def peak(handle=None):
    """Windows 进程高水位。其他平台从子进程读 rusage。"""
    if os.name == "nt":
        import ctypes as c
        from ctypes import wintypes as w

        class Memory(c.Structure):
            _fields_ = [
                ("cb", w.DWORD),
                ("faults", w.DWORD),
                ("peak", c.c_size_t),
                ("rest", c.c_size_t * 7),
            ]

        m = Memory()
        m.cb = c.sizeof(m)
        if c.windll.psapi.GetProcessMemoryInfo(
            w.HANDLE(handle if handle is not None else -1), c.byref(m), m.cb
        ):
            return m.peak
    elif handle is None:
        import resource
        import sys

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (
            1 if sys.platform == "darwin" else 1024
        )


def plan(a):
    if not math.isfinite(a.timeout) or a.timeout <= 0:
        raise ValueError("超时必须为有限正数")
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
    return {
        "sample_id": row["sample_id"],
        "name": row.get("project_name", ""),
        "category": row.get("category", "未分类"),
        "split": "development",
        "version": __version__,
        "parameters": {
            "stage": args.stage,
            "workers": args.workers,
            "timeout": args.timeout,
        },
        "stage": "A",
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
    diag = {"code": code, "message": message, "level": "error", "stage": step}
    item["diagnostics"].append(diag)
    if step == "A":
        item["A"] = state
    else:
        board = item["pcbs"][item["active"]]
        board["stages"][step] = state
        board["diagnostics"].append(diag)


def worker(path, refs, item, folder):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    # 固定使用显式凭据，开发机个人缓存不参与批量结果。
    os.environ["LOCALAPPDATA"] = str(folder / "tmp")
    os.environ["TMP"] = os.environ["TEMP"] = os.environ["TMPDIR"] = str(folder / "tmp")

    def checkpoint():
        item["peak_bytes"] = peak()
        save(folder / "progress.json", item)

    try:
        from .stages import evaluate

        evaluate(path, refs, item, folder, checkpoint)
    except Exception:  # noqa: BLE001 -- 子进程边界，原异常完整写入 ERROR
        fail(item, "ERROR", "EXCEPTION", traceback.format_exc())
    checkpoint()


def launch(job, args, folder):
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
    dest = folder / uuid.uuid4().hex
    (dest / "tmp").mkdir(parents=True)
    item["detail"] = dest.name + "/result.json"
    process = mp.get_context("spawn").Process(
        target=worker, args=(path, refs, item, dest)
    )
    start = time.monotonic()
    process.start()
    return (item, process, start, dest, index, key, root, refs)


def finish(task, reason=None):
    item, p, start, dest, index, key, root, refs = task
    if reason and p.is_alive():
        p.terminate()
        p.join(2)
        if p.is_alive():
            p.kill()
    p.join()
    elapsed = time.monotonic() - start
    memory = peak(p.sentinel)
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
    item.update(
        seconds=round(elapsed, 4),
        peak_bytes=memory or item["peak_bytes"],
        temp_bytes=sum(
            p.stat().st_size for p in (dest / "tmp").rglob("*") if p.is_file()
        ),
        exit_code=code,
    )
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
    rows = [init(j[0], a) for j in jobs]
    active = {}
    pos = 0
    cancelled = False

    def record(i, item):
        rows[i] = item
        with (out / "events.jsonl").open("a", encoding="utf8") as f:
            import json

            f.write(
                json.dumps(
                    {
                        "time": datetime.now(UTC).isoformat(),
                        "id": item["sample_id"],
                        "status": item["status"],
                        "path": item.get("detail"),
                        "seconds": item["seconds"],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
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
            if pos < len(jobs) and len(active) < a.workers:
                task = launch(jobs[pos], a, out)
                if isinstance(task, dict):
                    record(pos, task)
                else:
                    active[pos] = task
                pos += 1
            for i, t in list(active.items()):
                expired = time.monotonic() - t[2] >= a.timeout
                if expired or not t[1].is_alive():
                    record(i, finish(active.pop(i), "timeout" if expired else None))
            if active and (len(active) >= a.workers or pos == len(jobs)):
                time.sleep(0.04)
    except KeyboardInterrupt:
        cancelled = True
    finally:
        try:
            for i, t in active.items():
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
