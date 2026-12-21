import json
import math
import platform
from pathlib import Path
from tempfile import NamedTemporaryFile

import shapely
from shapely.geometry.base import BaseGeometry

from . import __version__
from .board import Builder, schematic_index
from .connectivity import connect, review_opens
from .detection import detect
from .geometry import GRID, MIL, QUAD, SAG
from .parser import issue, read_project
from .proof import digest, read_proof
from .provenance import build_source_summary, source_html


def analyze(
    path: str | Path,
    config: dict | None = None,
    pcb: str | None = None,
    *,
    pour_proof: str | Path | None = None,
    review_connectivity: bool = False,
) -> dict:
    """读取全部 PCB 或指定板，保留 Shapely 几何。

    review_connectivity 仅附加未采信缓存的 OPEN 对照证据，不改变导电区。
    """
    from .dc.instrumentation import count, stage

    with stage("project_read"):
        project, docs = read_project(path)
    count("project_reads")
    with stage("schematic_index"):
        sch = schematic_index(project, docs)
    result = {
        "schema": 1,
        "version": __version__,
        "python": platform.python_version(),
        "shapely": shapely.__version__,
        "units": {
            "length": "mm",
            "area": "mm²",
            "resistance": "Ω",
            "coordinate": "absolute Y up",
            "mm_per_mil": MIL,
            "snap_mm": GRID,
            "quadrant_segments": QUAD,
            "arc_sag_mm": SAG,
        },
        "project": project,
        "pcbs": [],
        "config": config or {},
    }
    candidates = [d for d in docs.values() if d.type == "PCB"]
    catalog = project["profile"]["pcbs"]
    candidates.sort(
        key=lambda d: list(catalog).index(d.id) if d.id in catalog else len(catalog)
    )
    names = {
        d.id: catalog.get(d.id, {}).get("title") or d.one("META").get("title") or d.id
        for d in candidates
    }
    if pcb:
        candidates = [d for d in candidates if pcb in (d.id, names[d.id])]
        if len(candidates) != 1:
            raise ValueError("PCB 名称缺失或不唯一，请指定 UUID")
    if not candidates:
        issue(
            project["diagnostics"],
            "NO_PCB",
            "无有效 PCB 文档",
            {"file": project["entry"]},
        )
    options = {}
    if config is not None:
        if (
            not isinstance(config, dict)
            or set(config) != {"pcbs"}
            or not isinstance(config["pcbs"], dict)
        ):
            raise ValueError("配置需要 pcbs 对象")
        for selector, spec in config["pcbs"].items():
            keys = [k for k, v in names.items() if selector in (k, v)]
            if len(keys) != 1 or keys[0] in options:
                raise ValueError(f"配置 PCB 不唯一或不存在 {selector}")
            if (
                not isinstance(spec, dict)
                or set(spec) - {"ports", "targets", "max_shunt_ohm", "small_current_mode"}
                or not isinstance(spec.get("targets", []), list)
                or not isinstance(spec.get("ports", {}), dict)
                or (
                    "small_current_mode" in spec
                    and not isinstance(spec["small_current_mode"], bool)
                )
            ):
                raise ValueError(f"配置字段不正确 {selector}")
            if "max_shunt_ohm" in spec and spec["max_shunt_ohm"] is not None:
                v = spec["max_shunt_ohm"]
                if (
                    isinstance(v, bool)
                    or not isinstance(v, (int, float))
                    or not math.isfinite(float(v))
                    or float(v) <= 0
                ):
                    raise ValueError(f"max_shunt_ohm 配置不正确 {selector}")
            options[keys[0]] = spec
    if pour_proof is not None and len(candidates) != 1:
        raise ValueError("显式重铺凭据需要指定唯一 PCB")
    project_hash = digest(project["files"])
    for d in candidates:
        builder = prepare_builder(d, project, docs, sch, pour_proof)
        reference = None
        if d.editor is not None and d.legacy_evidence:
            from .legacy_cam import CAM_ERRORS, complete, prepare

            try:
                reference = prepare(builder)
            except CAM_ERRORS as exc:
                issue(builder.log, "LEGACY_CAM", f"单文件工程覆铜未采信 · {exc}", d.src)
        if review_connectivity and d.editor is None:
            builder.review_candidates = {}
        with stage("board_build"):
            source_board = builder.build()
        with stage("connectivity"):
            board = connect(source_board)
        count("connectivity_builds")
        if builder.review_candidates:
            board["open_review"] = review_opens(board, builder.review_candidates)
            builder.review_candidates = None
        if reference is not None:
            try:
                complete(board, reference)
            except CAM_ERRORS as exc:
                # 临时采信的覆铜已经参与合并与跨层连通。整板复核失败后从源记录
                # 重新建模，避免在报告中留下未验证的实铜、孔壁连接或映射豁免。
                failed = board["legacy_cam"]
                proof_errors = [x for x in builder.log if x["code"] == "BAD_POUR_PROOF"]
                builder = Builder(d, project, docs, sch)
                builder.log.extend(proof_errors)
                issue(
                    builder.log,
                    "LEGACY_CAM",
                    f"整板制造数据核对失败，已撤回复验中的覆铜 · {exc}",
                    d.src,
                )
                board = connect(builder.build())
                board["legacy_cam"] = failed
            else:
                issue(
                    builder.log,
                    "LEGACY_VERIFIED",
                    f"{len(builder.verified_units)} 区覆铜已核对副本重铺结果、制造层、孔壁及焊盘",
                    d.src,
                    "info",
                )
        if d.editor is not None:
            from .legacy import reconcile_pins

            reconcile_pins(board)
        finish_board(board, project, docs, options.get(d.id, {}))
        board["input_sha256"] = project_hash
        board["project_info"] = {
            "entry": project["entry"], "metadata": project.get("metadata", {}),
            "document_version": d.head.get("version"),
        }
        result["pcbs"].append(board)
    if len(result["pcbs"]) == 1:
        result["source_summary"] = build_source_summary(
            result["pcbs"][0], config or {}
        )
    else:
        result["source_summary"] = build_source_summary(config=config or {})
    return result


def prepare_builder(d, project, docs, sch, pour_proof):
    builder = Builder(d, project, docs, sch)
    try:
        units, proof = read_proof(project, d, builder.stack, pour_proof)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        issue(builder.log, "BAD_POUR_PROOF", f"重铺凭据无效 · {exc}", d.src)
    else:
        if proof:
            builder.verified_units = units
            builder.out["pour_proof"] = proof
            issue(
                builder.log,
                "VERIFIED_POURS",
                f"{len(units)} 区覆铜已与同版重铺及制造层核对",
                d.src,
                "info",
                proof_sha256=proof["sha256"],
            )
    return builder


def finish_board(board, project, docs, options, *, detect_shunts=True):
    if detect_shunts:
        detect(board, options)
    board["blocked"] = any(x["level"] == "error" for x in board["diagnostics"]) or any(
        x["level"] == "error" and ("PCB", x["source"].get("doc")) not in docs
        for x in project["diagnostics"]
    )
    board["counts"] = {
        "components": len(board["components"]),
        "pads": len(board["pads"]),
        "nets": sum(n["active"] for n in board["nets"]),
        "tracks": sum(x["type"] in ("LINE", "ARC") for x in board["primitives"]),
        "vias": len(board["vias"]),
        "islands": len(board["islands"]),
        "regions": len({i["region"] for i in board["islands"]}),
    }


def encode(value):
    if isinstance(value, BaseGeometry):
        return json.loads(shapely.to_geojson(value))
    raise TypeError(type(value).__name__)


def serialize(result):
    from .dc.instrumentation import count, stage

    with stage("json_serialization"):
        data = json.dumps(
            result,
            ensure_ascii=False,
            allow_nan=False,
            default=encode,
            separators=(",", ":"),
        )
    count("json_serializations")
    return data


def _write(target: Path, text: str) -> None:
    # 先在输出目录落盘再替换，避免跟随旧文件链接写入被分析工程。
    with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_text(text, encoding="utf-8", newline="\n")
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def export(result: dict, folder: str | Path, html: bool = False) -> None:
    folder = Path(folder)
    folder.mkdir(exist_ok=True, parents=True)
    data = serialize(result)
    _write(folder / "project.json", data)
    if html:
        template = Path(__file__).with_name("viewer.html").read_text("utf-8")
        page = template.replace("DATA_BLOCK", data.replace("<", "\\u003c"))
        page = page.replace("</body>", source_html(result.get("source_summary")) + "</body>")
        page = page.replace("</html>", source_html(result.get("source_summary")) + "</html>") if "</body>" not in page else page
        _write(
            folder / "index.html",
            page,
        )
