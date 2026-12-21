"""重复运行公开/显式私有案例并生成统一性能与数值质量 JSON。"""

from __future__ import annotations

import argparse
import cProfile
import hashlib
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES_FILE = ROOT / "tools" / "benchmark_cases.json"
THREAD_ENV = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
    "BLIS_NUM_THREADS": "1",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def json_digest(value) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(data.encode("utf-8"))


def source_fingerprint() -> str:
    paths = sorted((ROOT / "src" / "kelvinscope").rglob("*.py"))
    paths += [Path(__file__).resolve(), CASES_FILE, ROOT / "tools" / "benchmark_schema.json"]
    digest = hashlib.sha256()
    for path in sorted(set(paths)):
        digest.update(path.relative_to(ROOT).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def process_memory() -> dict:
    """读取本进程高水位。每次运行由新子进程执行，彼此内存基线隔离。"""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(ProcessMemoryCounters),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        handle = kernel32.GetCurrentProcess()
        ok = psapi.GetProcessMemoryInfo(
            handle, ctypes.byref(counters), counters.cb
        )
        if ok:
            return {
                "working_set_bytes": int(counters.WorkingSetSize),
                "peak_working_set_bytes": int(counters.PeakWorkingSetSize),
                "private_bytes": int(counters.PrivateUsage),
                "peak_commit_bytes": int(counters.PeakPagefileUsage),
                "source": "Windows GetProcessMemoryInfo",
            }
    try:
        import resource

        value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if sys.platform != "darwin":
            value *= 1024
        return {
            "working_set_bytes": None,
            "peak_working_set_bytes": value,
            "private_bytes": None,
            "peak_commit_bytes": None,
            "source": "resource.getrusage(RUSAGE_SELF).ru_maxrss",
        }
    except (ImportError, AttributeError, OSError):
        return {
            "working_set_bytes": None,
            "peak_working_set_bytes": None,
            "private_bytes": None,
            "peak_commit_bytes": None,
            "source": "unavailable",
        }


def finite_values(values):
    return [float(v) for v in values if isinstance(v, (int, float)) and math.isfinite(v)]


def maximum(values):
    numbers = finite_values(values)
    return max(numbers) if numbers else None


def levels_from(result):
    levels = list(result.get("levels", []))
    for group in result.get("groups", []):
        levels.extend(group.get("levels", []))
    return levels


def quality_summary(result):
    levels = levels_from(result)
    analytical = result.get("analytical")
    analytical_error = None
    if isinstance(analytical, dict) and analytical.get("r_ohm"):
        reference = float(analytical["r_ohm"])
        analytical_error = maximum(
            abs(float(level["r_ohm"]) / reference - 1)
            for level in levels
            if level.get("r_ohm") is not None
        )
    attribution = [
        level.get("attribution", {})
        for level in levels
        if isinstance(level.get("attribution"), dict)
    ]
    candidate_order = []
    for channel in result.get("channels", []):
        order = channel.get("pair_order")
        scores = channel.get("pair_scores_ma")
        candidate_order.append(
            {
                "channel": channel.get("channel"),
                "ordered_pair_ids": order,
                "ordered_scores_ma": scores,
                "candidate_count": len(order) if isinstance(order, list) else 0,
                "recommendation": channel.get("action"),
                "rank_uncertain": channel.get("rank_uncertain"),
                "top": [
                    {
                        "point_ids": entry.get("point_ids"),
                        "robust_ma": entry.get("robust_ma"),
                        "mesh_ma": entry.get("mesh_ma"),
                        "reliable": entry.get("reliable"),
                    }
                    for entry in channel.get("top", [])
                ],
            }
        )
    changes = []
    for index, level in enumerate(levels):
        changes.append(
            {
                "level": index,
                "step_mm": level.get("step_mm"),
                "adaptive_vertices": level.get("adaptive_vertices"),
                "relative_change": level.get("relative_change"),
                "matrix_change": level.get("matrix_change"),
                "span_change": level.get("span_change"),
                "copper_change": level.get("copper_change"),
                "barrel_change_per_a": level.get("barrel_change_per_a"),
                "target_quantities": {
                    key: level.get(key)
                    for key in ("r_ohm", "matrix", "gain_error_pct", "coupling_ma_per_a")
                    if key in level
                },
            }
        )
    errors = result.get("diagnostics", [])
    error_count = sum(item.get("level") == "error" for item in errors)
    return {
        "status": result.get("status"),
        "analytical_relative_error": analytical_error,
        "parse_diagnostic_error_count": int(error_count),
        "kcl_max_per_a": maximum(level.get("max_kcl_per_a") for level in levels),
        "port_current_balance_max_per_a": maximum(
            level.get("imbalance_per_a") for level in levels
        ),
        "power_relative_error_max": maximum(
            level.get("power_relative_error") for level in levels
        ),
        "superposition_max_a": maximum(
            level.get("max_difference_a") for level in levels
        ),
        "target_quantity_mesh_changes": changes,
        "attribution_closure_max_ma_per_a": maximum(
            item.get("closure_ma_per_a") for item in attribution
        ),
        "attribution_records": [
            {
                key: item.get(key)
                for key in (
                    "reading_closure_ma_per_a",
                    "decomposition_closure_ma_per_a",
                    "end_to_end_closure_ma_per_a",
                    "closure_ma_per_a",
                    "limit_ma_per_a",
                    "adjoint_residual",
                )
                if key in item
            }
            for item in attribution
        ],
        "candidate_order": candidate_order or None,
        "unavailable_reasons": {
            "analytical_relative_error": (
                None if analytical_error is not None else "此案例没有独立解析参考值"
            ),
            "superposition_max_a": (
                None
                if maximum(level.get("max_difference_a") for level in levels) is not None
                else "此求解结果没有组合工况与响应矩阵对照"
            ),
            "attribution_closure_max_ma_per_a": (
                None if attribution else "此运行没有生成误差归因数据"
            ),
            "candidate_order": (
                None if candidate_order else "此运行没有执行取样点候选排序"
            ),
        },
        "numerical_checks": result.get("checks"),
    }


def result_inventory(result, config, threads):
    levels = levels_from(result)
    probes = len(config.get("probes", {}))
    probes += int(bool(config.get("series_shunt", {}).get("sense_minus")))
    probes += sum(
        int("sense_plus" in channel) + int("sense_minus" in channel)
        for channel in config.get("channels", [])
    )
    excitation_by_level = []
    for level in levels:
        units = level.get("units")
        cases = level.get("cases")
        unit_count = len(units) if isinstance(units, list) else 1
        case_count = len(cases) if isinstance(cases, list) else 0
        if result.get("groups") and not isinstance(units, list):
            unit_count = max(1, len(config.get("channels", [])))
            case_count = len(config.get("cases_a", []))
        excitation_by_level.append(
            {
                "unit_excitation_count": unit_count,
                "case_excitation_count": case_count,
            }
        )
    mesh = [
        {
            key: level.get(key)
            for key in ("step_mm", "adaptive_vertices", "nodes", "vertices", "cells", "matrix_nnz")
            if key in level
        }
        for level in levels
    ]
    return {
        "thread_settings": threads,
        "concurrency": {"benchmark_processes": 1, "case_workers": 1},
        "grid_settings": {
            "steps_mm": config.get("steps_mm"),
            "adaptive_vertices": config.get("adaptive_vertices"),
            "triangulation_max_nodes": 181000,
            "configuration_digest": json_digest(config),
        },
        "excitation_count": excitation_by_level,
        "probe_count": probes,
        "channels": len(config.get("channels", [])),
        "levels": mesh,
        "matrix_nonzeros_total": None,
    }


def _worker(args):
    for key, value in THREAD_ENV.items():
        os.environ[key] = value
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT))

    import numpy as np
    import scipy
    import shapely

    from kelvinscope.api import analyze, serialize
    from kelvinscope.dc import solve_board
    from kelvinscope.dc.instrumentation import Recorder, collect
    from kelvinscope.dc.optimization import optimize_board
    from kelvinscope.proof import digest

    config_path = Path(args.config).resolve()
    input_path = Path(args.input).resolve()
    proof_path = Path(args.proof).resolve() if args.proof else None
    config = json.loads(config_path.read_text(encoding="utf-8"))
    recorder = Recorder()
    profile = cProfile.Profile() if args.profile_file else None
    started = time.perf_counter()
    if profile:
        profile.enable()
    analysis = None
    with collect(recorder):
        analysis = analyze(
            input_path,
            pcb=config["pcb"],
            pour_proof=proof_path,
        )
        project_files = analysis["project"].get("files", {})
        if config.get("input_sha256") and config["input_sha256"] != digest(project_files):
            raise RuntimeError("配置绑定的工程摘要与本轮读取的输入不一致")
        board = analysis["pcbs"][0]
        if board.get("blocked"):
            raise RuntimeError(
                "输入工程被安全门槛阻断，基准没有运行求解器: "
                + json.dumps(board.get("diagnostics", []), ensure_ascii=False)
            )
        result = (
            optimize_board(board, config)
            if args.operation == "optimize"
            else solve_board(board, config)
        )
        output_json = serialize(result)
    runtime = time.perf_counter() - started
    if profile:
        profile.disable()
        profile.dump_stats(args.profile_file)

    field_payload = result.get("field", result.get("fields"))
    field_kind = "solver_fields"
    if field_payload is None:
        field_payload = [level.get("fields", []) for level in result.get("levels", [])]
    if args.operation == "optimize":
        field_kind = "candidate_unit_voltage_samples"
        field_payload = [
            {
                "channel": channel.get("channel"),
                "sides": [
                    {
                        "points": [
                            {
                                "xy_mm": point.get("xy_mm"),
                                "unit_v": point.get("unit_v"),
                            }
                            for point in side.get("points", [])
                        ],
                        "checks": side.get("consistency", []),
                    }
                    for side in channel.get("sides", [])
                ],
            }
            for channel in result.get("channels", [])
        ]
    field_bytes = len(
        json.dumps(field_payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        .encode("utf-8")
    )
    source_hash = source_fingerprint()
    project_files = analysis["project"].get("files", {})
    project_digest = json_digest(project_files)
    try:
        from threadpoolctl import threadpool_info

        thread_info = threadpool_info()
    except ImportError:
        thread_info = []
    threads = {
        "environment": THREAD_ENV,
        "threadpools": [
            {key: item.get(key) for key in ("internal_api", "prefix", "num_threads", "version")}
            for item in thread_info
        ],
    }
    memory = process_memory()
    stages = recorder.snapshot()
    inventory = result_inventory(result, config, threads)
    inventory["matrix_nonzeros_total"] = stages["operation_counts"].get(
        "matrix_nonzeros_total", 0
    )
    output = {
        "schema": "kelvinscope.benchmark-run.1",
        "case_id": args.case_id,
        "run_number": args.run_number,
        "operation": args.operation,
        "runtime_seconds": runtime,
        "output_json_bytes": len(output_json.encode("utf-8")),
        "field_output_bytes": field_bytes,
        "field_output_kind": field_kind,
        "memory": memory,
        "input": {
            "project_name": analysis["project"].get("name"),
            "project_files": project_files,
            "project_digest": project_digest,
            "config_digest": json_digest(config),
            "pour_proof_sha256": file_sha256(proof_path) if proof_path else None,
        },
        "software": {
            "kelvinscope": result.get("version", analysis.get("version")),
            "python": platform.python_version(),
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "shapely": shapely.__version__,
        },
        "source_fingerprint": source_hash,
        "stage_seconds": stages["stage_seconds"],
        "operation_counts": stages["operation_counts"],
        "inventory": inventory,
        "numerical_quality": quality_summary(result),
    }
    Path(args.run_file).write_text(
        json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return 0


def median_number(values):
    nums = [value for value in values if isinstance(value, (int, float)) and math.isfinite(value)]
    return statistics.median(nums) if nums else None


def summarize_case(case_id, operation, title, runs, tags, relative_input):
    stage_names = sorted(
        {name for run in runs for name in run.get("stage_seconds", {})}
    )
    stage_medians = {
        name: median_number(run.get("stage_seconds", {}).get(name) for run in runs)
        for name in stage_names
    }
    first = runs[0]
    quality = first["numerical_quality"]
    inventory = first["inventory"]
    candidate_signatures = [
        json_digest(run["numerical_quality"].get("candidate_order")) for run in runs
    ]
    quality = dict(quality)
    quality["status_each"] = [run["numerical_quality"].get("status") for run in runs]
    quality["candidate_order_consistent_across_repetitions"] = (
        len(set(candidate_signatures)) == 1
    )
    return {
        "id": case_id,
        "title": title,
        "operation": operation,
        "tags": tags,
        "input_summary": {
            "path": relative_input,
            "project_files": first["input"]["project_files"],
            "project_digest": first["input"]["project_digest"],
            "config_digest": first["input"]["config_digest"],
            "pour_proof_sha256": first["input"].get("pour_proof_sha256"),
            "source_fingerprint": first["source_fingerprint"],
            "identical_across_repetitions": len(
                {
                    (
                        run["input"]["project_digest"],
                        run["input"]["config_digest"],
                        run["source_fingerprint"],
                    )
                    for run in runs
                }
            )
            == 1,
        },
        "inventory": inventory,
        "performance": {
            "repetitions": len(runs),
            "runtime_median_seconds": median_number(r["runtime_seconds"] for r in runs),
            "runtime_seconds_each": [r["runtime_seconds"] for r in runs],
            "peak_working_set_median_bytes": median_number(
                r["memory"].get("peak_working_set_bytes") for r in runs
            ),
            "peak_commit_median_bytes": median_number(
                r["memory"].get("peak_commit_bytes") for r in runs
            ),
            "field_output_bytes_median": median_number(r["field_output_bytes"] for r in runs),
            "field_output_kind": runs[0].get("field_output_kind"),
            "output_json_bytes_median": median_number(r["output_json_bytes"] for r in runs),
            "stage_median_seconds": stage_medians,
            "stage_seconds_each": [r["stage_seconds"] for r in runs],
            "operation_counts_each": [r["operation_counts"] for r in runs],
            "memory_source": runs[0]["memory"]["source"],
            "cprofile_used_for_acceptance": False,
        },
        "numerical_quality": quality,
        "runs": runs,
    }


def write_report(folder: Path, summary: dict):
    lines = [
        f"# {'私有' if summary['scope'] == 'private' else '公开'}性能与数值质量基准",
        "",
        f"重复次数为 {summary['run_configuration']['repetitions']}，性能汇总使用中位数。",
        "cProfile 若有生成，仅用于定位热点，不参与性能验收。",
        "",
        "| 案例 | 状态 | 中位耗时（秒） | 峰值工作集（MiB） | 场输出（MiB） | 自由度/节点 | 矩阵非零元 | 激励档数 |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for case in summary["cases"]:
        latest = case["inventory"]["levels"][-1] if case["inventory"]["levels"] else {}
        peak = case["performance"].get("peak_working_set_median_bytes")
        field = case["performance"].get("field_output_bytes_median")
        levels = case["inventory"].get("excitation_count", [])
        lines.append(
            "| {id} | {status} | {runtime} | {memory} | {field} | {nodes} | {nnz} | {exc} |".format(
                id=case["id"],
                status=case["numerical_quality"].get("status"),
                runtime=f"{case['performance']['runtime_median_seconds']:.3f}",
                memory=f"{peak / 1048576:.1f}" if peak is not None else "n/a",
                field=f"{field / 1048576:.2f}" if field is not None else "n/a",
                nodes=latest.get("nodes", latest.get("vertices", "n/a")),
                nnz=latest.get("matrix_nnz", "n/a"),
                exc=sum(x["unit_excitation_count"] + x["case_excitation_count"] for x in levels),
            )
        )
    lines.extend(["", "## 阶段耗时", ""])
    for case in summary["cases"]:
        lines.append(f"### {case['id']}")
        lines.append("")
        if case["performance"]["stage_median_seconds"]:
            for name, value in case["performance"]["stage_median_seconds"].items():
                lines.append(f"- `{name}` 中位数 {value:.6f} s")
        else:
            lines.append("没有捕获到内部阶段计时。")
        lines.append("")
    (folder / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def new_output_root(requested: Path | None) -> Path:
    if requested is not None:
        path = requested.resolve()
        if path.exists():
            raise FileExistsError(f"为保护既有输出，拒绝复用目录 {path}")
        path.mkdir(parents=True)
        return path
    base = ROOT / "outputs"
    base.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for suffix in range(1000):
        name = f"benchmark-{stamp}" + (f"-{suffix:02d}" if suffix else "")
        path = base / name
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise FileExistsError("无法分配新的基准输出目录")


def resolve_public(relative: str) -> Path:
    path = (ROOT / relative).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError(f"公开案例路径超出项目目录 {relative}")
    if not path.exists():
        raise FileNotFoundError(path)
    return path


def execute_case(spec: dict, scope: str, output: Path, repetitions: int, profile: bool):
    case_folder = output / spec["id"]
    case_folder.mkdir(parents=True, exist_ok=False)
    run_paths = []
    script = Path(__file__).resolve()
    input_path = Path(spec["input"]).resolve()
    config_path = Path(spec["config"]).resolve()
    proof_path = Path(spec["proof"]).resolve() if spec.get("proof") else None
    for number in range(1, repetitions + 1):
        run_file = case_folder / f"run-{number:02d}.json"
        command = [
            sys.executable,
            str(script),
            "--worker",
            "--case-id",
            spec["id"],
            "--input",
            str(input_path),
            "--config",
            str(config_path),
            "--operation",
            spec["operation"],
            "--run-number",
            str(number),
            "--run-file",
            str(run_file),
        ]
        if proof_path:
            command.extend(["--proof", str(proof_path)])
        env = os.environ.copy() | THREAD_ENV
        log_path = case_folder / f"run-{number:02d}.log"
        process = subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        log_path.write_text(
            process.stdout + process.stderr,
            encoding="utf-8",
        )
        if process.returncode:
            raise RuntimeError(
                f"{spec['id']} 第 {number} 次运行失败，退出码 {process.returncode}，见 {log_path}"
            )
        run_paths.append(run_file)
    if profile:
        profile_file = case_folder / "cprofile.pstats"
        profile_run = case_folder / "profile-run.json"
        command = [
            sys.executable,
            str(script),
            "--worker",
            "--case-id",
            spec["id"],
            "--input",
            str(input_path),
            "--config",
            str(config_path),
            "--operation",
            spec["operation"],
            "--run-number",
            "profile",
            "--run-file",
            str(profile_run),
            "--profile-file",
            str(profile_file),
        ]
        if proof_path:
            command.extend(["--proof", str(proof_path)])
        profiled = subprocess.run(
            command,
            cwd=ROOT,
            env=os.environ.copy() | THREAD_ENV,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        (case_folder / "cprofile.log").write_text(
            profiled.stdout + profiled.stderr, encoding="utf-8"
        )
        if profiled.returncode:
            raise RuntimeError(f"{spec['id']} cProfile 附加运行失败")
    runs = [json.loads(path.read_text(encoding="utf-8")) for path in run_paths]
    relative_input = (
        input_path.relative_to(ROOT).as_posix()
        if scope == "public" and input_path.is_relative_to(ROOT)
        else str(input_path)
    )
    return summarize_case(
        spec["id"], spec["operation"], spec["title"], runs, spec.get("tags", []), relative_input
    )


def base_summary(scope: str, repetitions: int, cases: list[dict]) -> dict:
    source_hash = source_fingerprint()
    env = {key: os.environ.get(key, THREAD_ENV[key]) for key in THREAD_ENV}
    first = cases[0]["runs"][0] if cases else {}
    return {
        "schema": "kelvinscope.benchmark.1",
        "scope": scope,
        "created_utc": datetime.now(UTC).isoformat(),
        "software": first.get("software", {}),
        "source_fingerprint": source_hash,
        "run_configuration": {
            "repetitions": repetitions,
            "runner_concurrency": 1,
            "thread_environment": env,
            "mesh_settings": "Per case, exact steps_mm and adaptive_vertices are stored in inventory.grid_settings.",
            "cprofile_is_acceptance_metric": False,
        },
        "cases": cases,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="运行统一性能与数值质量基准")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--case", action="append", dest="selected_cases")
    parser.add_argument("--include-private", action="store_true")
    parser.add_argument("--private-id", default="private-project")
    parser.add_argument("--private-project", type=Path)
    parser.add_argument("--private-config", type=Path)
    parser.add_argument("--private-proof", type=Path)
    parser.add_argument("--cprofile", action="store_true")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--case-id", help=argparse.SUPPRESS)
    parser.add_argument("--input", help=argparse.SUPPRESS)
    parser.add_argument("--config", help=argparse.SUPPRESS)
    parser.add_argument("--proof", help=argparse.SUPPRESS)
    parser.add_argument("--operation", choices=["solve", "optimize"], help=argparse.SUPPRESS)
    parser.add_argument("--run-number", help=argparse.SUPPRESS)
    parser.add_argument("--run-file", help=argparse.SUPPRESS)
    parser.add_argument("--profile-file", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.worker:
        required = (args.case_id, args.input, args.config, args.operation, args.run_number, args.run_file)
        if not all(required):
            parser.error("基准 worker 参数不完整")
        return _worker(args)
    if args.repetitions < 1:
        parser.error("--repetitions 须为正整数")
    private_args = (args.private_project, args.private_config, args.private_proof)
    if args.include_private and not all(private_args):
        parser.error("显式私有案例需要 --private-project、--private-config 和 --private-proof")
    if not args.include_private and any(private_args):
        parser.error("传入私有路径时必须显式指定 --include-private")

    manifest = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    selected = set(args.selected_cases or [case["id"] for case in manifest["cases"]])
    unknown = selected - {case["id"] for case in manifest["cases"]}
    if unknown:
        parser.error("未知公开案例 " + ", ".join(sorted(unknown)))
    public_specs = []
    for item in manifest["cases"]:
        if item["id"] not in selected:
            continue
        spec = dict(item)
        spec["input"] = resolve_public(item["input"])
        spec["config"] = resolve_public(item["config"])
        spec["proof"] = resolve_public(item["pour_proof"]) if item.get("pour_proof") else None
        public_specs.append(spec)

    output = new_output_root(args.output_dir)
    public_root = output / "public"
    public_root.mkdir()
    (public_root / "cases.json").write_text(
        json.dumps(
            {"schema": manifest["schema"], "cases": [item for item in manifest["cases"] if item["id"] in selected]},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    public_cases = []
    failures = []
    for spec in public_specs:
        try:
            public_cases.append(execute_case(spec, "public", public_root, args.repetitions, args.cprofile))
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            # 每个案例独立进程，失败后继续剩余清单。
            failures.append({"scope": "public", "case": spec["id"], "error": str(exc)})
    public_summary = base_summary("public", args.repetitions, public_cases)
    public_summary["failures"] = [item for item in failures if item["scope"] == "public"]
    (public_root / "summary.json").write_text(
        json.dumps(public_summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    if public_cases:
        write_report(public_root, public_summary)

    private_summary = None
    if args.include_private:
        private_root = output / "private"
        private_root.mkdir()
        private_spec = {
            "id": args.private_id,
            "title": "显式启用的外部工程基准",
            "input": args.private_project.resolve(),
            "config": args.private_config.resolve(),
            "proof": args.private_proof.resolve(),
            "operation": "solve",
            "tags": ["private", "multilayer", "via", "two-channel"],
        }
        try:
            case = execute_case(private_spec, "private", private_root, args.repetitions, args.cprofile)
            private_summary = base_summary("private", args.repetitions, [case])
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            failure = {"scope": "private", "case": args.private_id, "error": str(exc)}
            failures.append(failure)
            private_summary = base_summary("private", args.repetitions, [])
            private_summary["failures"] = [failure]
        (private_root / "summary.json").write_text(
            json.dumps(private_summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        if private_summary["cases"]:
            write_report(private_root, private_summary)

    (output / "run_metadata.json").write_text(
        json.dumps(
            {
                "schema": "kelvinscope.benchmark-run-metadata.1",
                "created_utc": datetime.now(UTC).isoformat(),
                "source_fingerprint": source_fingerprint(),
                "public_summary": "public/summary.json",
                "private_summary": "private/summary.json" if args.include_private else None,
                "failures": failures,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(output)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
