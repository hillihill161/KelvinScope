"""只使用公开输入的完整演示，所有结果写入新的独立目录。"""

import argparse
import contextlib
import hashlib
import json
import math
import tempfile
import webbrowser
from pathlib import Path

from kelvinscope import __version__
from kelvinscope.cli import main as cli


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text("utf8"))


def hashes(folder):
    return {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in folder.rglob("*")
        if p.is_file()
    }


def run(examples, output_root):
    examples = Path(examples).resolve()
    output_root = Path(output_root).resolve()
    require(not output_root.is_relative_to(examples), "输出不得位于示例输入内")
    output_root.mkdir(parents=True, exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix="demo-", dir=output_root))
    initial = hashes(examples)
    revision = examples / "revision"
    calls = [
        [
            "solve",
            examples / "fem/K01-Bar",
            "--config",
            examples / "dc/bar.json",
            "-o",
            destination / "bar",
        ],
        [
            "solve",
            examples / "fem/KS-Layers",
            "--config",
            examples / "dc/dual.json",
            "-o",
            destination / "dual",
        ],
        [
            "optimize",
            revision / "before",
            "--config",
            revision / "config.json",
            "-o",
            destination / "optimize",
        ],
        [
            "compare",
            revision / "before",
            revision / "after",
            "--config",
            destination / "optimize/config.json",
            "--recommendation",
            destination / "optimize/recommended.json",
            "--refine-mm",
            "0.08",
            "-o",
            destination / "compare",
        ],
    ]
    with (destination / "commands.log").open("w", encoding="utf8") as log:
        for args in calls:
            log.write(json.dumps(list(map(str, args)), ensure_ascii=False) + "\n")
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                code = cli(list(map(str, args)))
            require(
                code == 0,
                f"命令失败，退出码 {code}，详见 {destination / 'commands.log'}",
            )
    bar = read(destination / "bar/dc.json")
    resistance = bar["levels"][-1]["r_ohm"]
    require(abs(resistance / 0.0005 - 1) <= 0.02, "铜条解析参考超差")
    dual = read(destination / "dual/dc.json")
    matrix = dual["levels"][-1]["matrix"]
    require(
        all(
            math.isclose(value, expected, rel_tol=1e-9, abs_tol=1e-12)
            for row, target in zip(matrix, [[1.04, 0.04], [0.04, 1.04]], strict=True)
            for value, expected in zip(row, target, strict=True)
        ),
        "双通道矩阵超差",
    )
    zero = next(
        case for case in dual["levels"][-1]["cases"] if case["actual_a"] == [0, 5]
    )
    require(
        all(
            math.isclose(a, b, abs_tol=1e-10)
            for a, b in zip(zero["indicated_a"], [0.2, 5.2], strict=True)
        ),
        "零电流耦合读数错误",
    )
    compared = read(destination / "compare/comparison.json")
    rows = compared["rows"]
    require(
        compared["stable"] and compared["track_counts"] == {"modified": 1},
        "改线几何或稳定性检查失败",
    )
    require(len(rows) == 3 and rows[1]["actual_gain_ma"] > 0, "改线收益未得到复算支持")
    require(
        math.isclose(
            rows[2]["recalculated_signed_ma"],
            -rows[1]["recalculated_signed_ma"],
            abs_tol=1e-8,
        ),
        "反向电流不一致",
    )
    require(rows[0]["actual_gain_pct"] is None, "零电流不应报告改善百分比")
    reports = [
        "bar/dc.html",
        "dual/dc.html",
        "optimize/index.html",
        "compare/index.html",
    ]
    require(
        all((destination / name).stat().st_size > 1000 for name in reports),
        "报告缺失或为空",
    )
    require(hashes(examples) == initial, "演示改变了输入")
    verified = {
        "version": __version__,
        "resistance_ohm": resistance,
        "matrix": matrix,
        "zero_current_indicated_a": zero["indicated_a"],
        "modified_tracks": compared["track_counts"],
        "comparison_rows": len(rows),
        "before_error_ma": rows[1]["E0_ma"],
        "after_error_ma": rows[1]["Er_ma"],
        "gain_ma": rows[1]["actual_gain_ma"],
        "inputs_sha256": initial,
        "scope": "合成夹具的直流数值回归，未做客户端 DRC 和实板测量",
    }
    (destination / "verified.json").write_text(
        json.dumps(verified, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    links = "".join(f'<li><a href="{name}">{name}</a></li>' for name in reports)
    (destination / "index.html").write_text(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>KelvinScope 公开演示</title>'
        "<h1>公开演示通过</h1><p>铜条、双通道、取样点优化和实际走线修改后的独立复算。</p>"
        f'<ul>{links}<li><a href="verified.json">验证数据</a></li></ul>'
        "<p>合成夹具的直流数值回归，未做客户端 DRC 和实板测量。</p></html>",
        encoding="utf8",
    )
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description="运行自包含公开案例")
    parser.add_argument(
        "--examples",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "examples",
    )
    parser.add_argument("--output-root", type=Path, default=Path("runs"))
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args(argv)
    result = run(args.examples, args.output_root)
    print(result)
    if args.open:
        webbrowser.open((result / "index.html").as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
