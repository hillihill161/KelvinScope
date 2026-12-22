"""纯 Python 的直流业务编排入口。

CLI 和桌面 worker 共用这里的三条业务链。参数已经在调用方完成解析，
本模块只负责读取配置、调用数值核心、导出既有结果文件并返回结构化状态。
"""

import hashlib
from pathlib import Path

from shapely import GEOSException

from .. import __version__
from ..api import serialize
from ..parser import check_output, loads, project_entry
from ..provenance import build_source_summary
from .model import DCError

RESULT_FILES = {
    "solve": "dc.json",
    "optimize": "optimization.json",
    "compare": "comparison.json",
}


def _read_config(config):
    """读取显式配置参数并保留文件摘要。

    CLI 和 GUI 通常传入 ``input.json``，测试及其他 Python 调用者也可以
    直接传入字典。文件配置的摘要沿用 CLI 既有的原始字节 SHA-256。
    """

    if isinstance(config, (str, Path)):
        path = Path(config)
        raw = path.read_bytes()
        return loads(raw.decode("utf-8-sig")), hashlib.sha256(raw).hexdigest()
    if not isinstance(config, dict):
        raise TypeError("配置必须是 JSON 文件或字典")
    return dict(config), None


def _write_diagnostics(output, detail):
    Path(output).mkdir(parents=True, exist_ok=True)
    (Path(output) / "diagnostics.json").write_text(serialize(detail), "utf8")


def _execution(kind, output, data=None, *, error=None, returncode=0, status=None):
    output = Path(output)
    if status is None:
        status = data.get("status") if isinstance(data, dict) else "rejected"
    return {
        "kind": kind,
        "status": status,
        "returncode": int(returncode),
        "data": data,
        "error": error,
        "output": output,
        "result": output / RESULT_FILES[kind],
        "diagnostics": error,
    }


def solve(path, config, output, *, pour_proof=None, source_state=None):
    """执行直流求解并导出既有 ``dc.*`` 文件。"""

    from .report import export_dc
    from .solve import solve_project

    output = Path(output)
    if Path(path).exists():
        check_output(project_entry(path), output)
    if isinstance(config, (str, Path)) and Path(config).resolve() in {
        (output / name).resolve()
        for name in (
            "dc.html",
            "dc.json",
            "convergence.csv",
            "layers.csv",
            "barrels.csv",
            "source-summary.json",
        )
    }:
        raise ValueError("不能覆盖工况配置")

    settings = None
    config_digest = None
    try:
        settings, config_digest = _read_config(config)
        result = solve_project(
            path, settings, pour_proof=pour_proof, source_state=source_state
        )
        returncode = int(result["status"] == "review")
    except (DCError, ValueError, OSError, GEOSException) as exc:
        detail = (
            exc.detail
            if isinstance(exc, DCError)
            else {"code": "INPUT", "message": str(exc)}
        )
        returncode = 2 if detail["code"] in (
            "CONFIG",
            "MISSING",
            "PARAMETER",
            "MESH_STEP",
            "INPUT",
        ) else 1
        response = isinstance(settings, dict) and (
            "channels" in settings or "cases_a" in settings
        )
        result = {
            "schema": "kelvinscope.response.1" if response else "kelvinscope.dc.1",
            "version": __version__,
            "status": "rejected",
            "error": detail,
            "settings": settings,
            "entry": Path(path).name,
        }
        if response and settings.get("engine") == "differential":
            result["schema"] = "kelvinscope.differential.1"

    result["config_sha256"] = config_digest
    if "source_summary" not in result:
        result["source_summary"] = build_source_summary(
            config=settings or {}, state=source_state, result=result
        )
    export_dc(result, output)
    if result["status"] == "rejected":
        _write_diagnostics(output, result["error"])
    return _execution(
        "solve",
        output,
        result,
        error=result.get("error"),
        returncode=returncode,
    )


def optimize(path, config, output, *, pour_proof=None, source_state=None):
    """执行取样优化并导出既有优化报告文件。"""

    from .optimization import optimize_project
    from .optimization_report import export_optimization

    entry = project_entry(path)
    if entry.suffix.lower() != ".eprj3":
        raise ValueError("优化入口需要离线 .eprj3 工程")
    output = Path(output)
    check_output(entry, output)
    if output.exists() and any(output.iterdir()):
        raise ValueError("请指定新的优化目录，已有结果保持不变")
    cfg, _ = _read_config(config)
    try:
        data = optimize_project(
            entry, cfg, pour_proof=pour_proof, source_state=source_state
        )
    except (DCError, GEOSException, ArithmeticError) as exc:
        error = (
            exc.detail
            if isinstance(exc, DCError)
            else {"code": "NUMERIC", "message": str(exc)}
        )
        data = {
            "schema": "kelvinscope.optimization.1",
            "version": __version__,
            "status": "rejected",
            "settings": cfg,
            "error": error,
            "input": error.get("input"),
        }
        data["source_summary"] = build_source_summary(
            config=cfg, state=source_state, result=data
        )
        export_optimization(data, output)
        return _execution(
            "optimize",
            output,
            data,
            error=error,
            returncode=2
            if error["code"] in ("CONFIG", "PARAMETER", "MISSING", "MESH_STEP")
            else 1,
        )
    export_optimization(data, output)
    return _execution("optimize", output, data)


def compare(
    path,
    revised,
    config,
    recommendation,
    output,
    *,
    pour_proof=None,
    revised_proof=None,
    probe_map=None,
    pcb=None,
    channel=None,
    workers=1,
    refine_mm=None,
    source_state=None,
):
    """执行改板复算并导出既有比较文件。"""

    from .comparison import evaluate, prepare, read, refine, save
    from .recalculation import solve_version

    output = Path(output)
    for item in (path, revised):
        entry = project_entry(item)
        check_output(entry, output)
        if entry.suffix.lower() != ".eprj3":
            raise DCError("FORMAT", "比较仅支持离线 .eprj3")
    if output.exists() and any(output.iterdir()):
        raise DCError("OUTPUT", "请指定新的输出目录")
    output.mkdir(parents=True, exist_ok=True)
    try:
        cfg, rec = read(config), read(recommendation)
        boards, meta, diff = prepare(
            path,
            revised,
            cfg,
            rec,
            before_proof=pour_proof,
            after_proof=revised_proof,
            mapping=read(probe_map) if probe_map else None,
            pcb=pcb,
            channel=channel,
        )
        refine(meta, refine_mm)
        meta["source_summary"], meta["revised_source_summary"] = [
            build_source_summary(board, current, state=source_state)
            for board, current in zip(boards, meta["configs"], strict=True)
        ]
        folders = [output / "before", output / "after"]
        for index, (board, current, folder) in enumerate(
            zip(boards, meta["configs"], folders, strict=True)
        ):
            solve_version(
                board,
                current,
                folder,
                workers=workers,
                prediction_steps=len(rec["settings"]["steps_mm"])
                if index == 0
                else None,
            )
        data = evaluate(meta, rec, folders, boards)
        save(output, data, diff)
        return _execution(
            "compare",
            output,
            data,
            returncode=int(not data["stable"]),
            status="review" if not data["stable"] else "stable",
        )
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        detail = (
            exc.detail
            if isinstance(exc, DCError)
            else {"code": "INVALID", "message": str(exc)}
        )
        _write_diagnostics(output, detail)
        return _execution(
            "compare", output, error=detail, returncode=2, status="rejected"
        )


def execute(kind, *, path, config, output, source_state=None, **options):
    """按业务类型分派统一执行入口。"""

    if kind == "solve":
        return solve(
            path,
            config,
            output,
            pour_proof=options.get("pour_proof"),
            source_state=source_state,
        )
    if kind == "optimize":
        return optimize(
            path,
            config,
            output,
            pour_proof=options.get("pour_proof"),
            source_state=source_state,
        )
    if kind == "compare":
        return compare(
            path,
            options["revised"],
            config,
            options["recommendation"],
            output,
            pour_proof=options.get("pour_proof"),
            revised_proof=options.get("revised_proof"),
            probe_map=options.get("probe_map"),
            pcb=options.get("pcb"),
            channel=options.get("channel"),
            workers=options.get("workers", 1),
            refine_mm=options.get("refine_mm"),
            source_state=source_state,
        )
    raise ValueError(f"未知业务类型 {kind}")
