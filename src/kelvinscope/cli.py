"""本地 CLI 仅在显式导出时写结果目录。"""

import argparse
import json
import sys
import traceback
from pathlib import Path

from . import __version__
from .api import analyze, export
from .parser import check_output, loads, project_entry


def main(argv=None, *, source_state=None):
    cli = argparse.ArgumentParser(
        prog="kelvinscope",
        description="嘉立创 EDA 专业版 · .eprj3 离线分析 / .eprj2 通过本机 EDA CLI 读取副本",
    )
    cli.add_argument("--version", action="version", version=__version__)
    sub = cli.add_subparsers(dest="cmd", required=True)
    from .batch import arguments

    arguments(sub)
    cleanup = sub.add_parser("cleanup-temp", help="精确清理带归属记录的本程序临时副本")
    cleanup.add_argument("path", type=Path, help="错误提示中记录的单个临时目录")
    solve = sub.add_parser("solve", help="求解单层、多层及双侧差分采样响应矩阵")
    solve.add_argument("path", type=Path, help=".eprj3 / .eprj2 工程入口或目录")
    solve.add_argument(
        "--config",
        type=Path,
        required=True,
        help="直流工况 JSON，可用 engine=differential 指定多路独立端口",
    )
    solve.add_argument("-o", "--output", type=Path, required=True, help="独立输出目录")
    solve.add_argument("--pour-proof", type=Path, help="可信的同版重铺复验 JSON")
    electrothermal = sub.add_parser("electrothermal", help="受控稳态电热交替迭代，结果独立保存")
    electrothermal.add_argument("config", type=Path, help="稳态电热输入 JSON")
    electrothermal.add_argument("-o", "--output", type=Path, required=True, help="独立电热结果目录")
    opt = sub.add_parser("optimize", help="只读搜索 Kelvin 差分取样点并比较接触与网格")
    opt.add_argument("path", type=Path, help=".eprj3 工程目录或入口")
    opt.add_argument("--config", type=Path, required=True, help="differential 工况与 optimization 设置")
    opt.add_argument("-o", "--output", type=Path, required=True, help="新的结果目录")
    opt.add_argument("--pour-proof", type=Path, help="同版可信覆铜复验 JSON")
    cmp = sub.add_parser("compare", help="核验改板图元、同工况复算并对照推荐")
    cmp.add_argument("path", type=Path, help="原始 .eprj3 工程")
    cmp.add_argument("revised", type=Path, help="改后 .eprj3 工程")
    cmp.add_argument("--config", type=Path, required=True, help="原优化输出的 config.json")
    cmp.add_argument("--recommendation", type=Path, required=True, help="recommended.json")
    cmp.add_argument("--pour-proof", type=Path, help="原板覆铜复验凭据")
    cmp.add_argument("--revised-proof", type=Path, help="改板覆铜复验凭据")
    cmp.add_argument("--probe-map", type=Path, help="新增或改接高阻测量端 JSON")
    cmp.add_argument("--pcb", help="原板名称或 UUID，默认按推荐 UUID")
    cmp.add_argument("--channel", help="只列指定通道，保留全部激励")
    cmp.add_argument("--workers", type=int, choices=range(1, 5), default=1)
    cmp.add_argument("--refine-mm", type=float, help="两版统一追加一档更细网格，保留原推荐档")
    cmp.add_argument("-o", "--output", type=Path, required=True, help="新结果目录")
    for name in (
        "inspect",
        "parse",
        "render",
        "validate",
        "list-nets",
        "list-components",
    ):
        p = sub.add_parser(name)
        p.add_argument("path", type=Path, help=".eprj3 / .eprj2 工程入口或目录")
        p.add_argument("--pcb", help="PCB 名称或 UUID，默认全部")
        p.add_argument("--config", type=Path, help="端口配置 JSON")
        p.add_argument("--pour-proof", type=Path, help="可信的同版重铺复验 JSON")
        if name in ("parse", "render"):
            p.add_argument("-o", "--output", required=True, type=Path)
    a = cli.parse_args(argv)
    try:
        if a.cmd == "batch":
            from .batch.runner import run

            return run(a)
        if a.cmd == "cleanup-temp":
            from .tempfiles import cleanup as cleanup_copy

            result = cleanup_copy(a.path)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["removed"] else 1
        if a.cmd in ("solve", "optimize", "compare"):
            from .dc.application import execute

            options = {"pour_proof": getattr(a, "pour_proof", None)}
            if a.cmd == "compare":
                options.update(
                    revised=a.revised,
                    recommendation=a.recommendation,
                    revised_proof=a.revised_proof,
                    probe_map=a.probe_map,
                    pcb=a.pcb,
                    channel=a.channel,
                    workers=a.workers,
                    refine_mm=a.refine_mm,
                )
            result = execute(
                a.cmd,
                path=a.path,
                config=a.config,
                output=a.output,
                source_state=source_state,
                **options,
            )
            if result["status"] == "rejected":
                error = result.get("error") or {}
                print(
                    f"{error.get('code', 'INVALID')} {error.get('message', '')}",
                    file=sys.stderr,
                )
            else:
                print(result["status"], result["result"].resolve())
            return result["returncode"]
        if a.cmd == "electrothermal":
            from .electrothermal import command

            return command(a.config, a.output)
        entry = project_entry(a.path)
        if a.cmd in ("parse", "render"):
            check_output(entry, a.output)
        cfg = loads(a.config.read_text("utf-8-sig")) if a.config else None
        result = analyze(entry, cfg, a.pcb, pour_proof=a.pour_proof)
        project = result["project"]
        if a.cmd in ("parse", "render"):
            export(result, a.output, a.cmd == "render")
            print(a.output.resolve())
        print(f"{project['name']} · {len(result['pcbs'])} PCB")
        if a.cmd == "inspect":
            print(json.dumps(project["profile"], ensure_ascii=False, indent=2))

        def report(diags):
            for x in diags:
                s = x["source"]
                print(
                    f"{x['level']} {x['code']} {s.get('file', '')}:{s.get('line', '')} {x['message']}",
                    file=sys.stderr,
                )

        report(project["diagnostics"])
        for b in result["pcbs"]:
            if "editor" in b:
                ed = b["editor"]
                print(
                    f"EDA 副本读取 · 文档版本 {b['edit_version']} · 器件焊盘 {len(ed['pins'])} · 实铜缓存 {ed['poured']} · DRC {'通过' if ed['drc'] else '未通过'}"
                )
            print(
                b["name"],
                b["uuid"],
                b.get("size_mm"),
                b["counts"],
                "阻断" if b["blocked"] else "已解析",
            )
            report(d for d in b["diagnostics"] if d not in project["diagnostics"])
            if a.cmd == "list-nets":
                for n in b["nets"]:
                    print(
                        n["name"],
                        len(n["pads"]),
                        "焊盘",
                        len(n["islands"]),
                        "铜岛",
                        len(n["regions"]),
                        "导电区",
                        round(n["area_mm2"], 6),
                        "mm²",
                    )
            if a.cmd == "list-components":
                for c in b["components"]:
                    print(
                        *(
                            c[k]
                            for k in (
                                "ref",
                                "part",
                                "value",
                                "footprint",
                                "lcsc",
                                "center_mm",
                                "layer",
                            )
                        )
                    )
        failed = any(b["blocked"] for b in result["pcbs"]) or any(
            x["level"] == "error" for x in project["diagnostics"]
        )
        return int(failed)
    except (OSError, ValueError) as e:
        print(f"输入或输出错误 · {e}", file=sys.stderr)
        return 2
    except (TypeError, ArithmeticError, RuntimeError, LookupError, AttributeError):
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
