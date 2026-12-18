"""隔离便携包启动器，运行前核对包内白名单文件摘要。"""

import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.dont_write_bytecode = True
sys.path.insert(0, str(APP))


def verify():
    manifest_path = ROOT / "manifest.sha256.json"
    manifest = json.loads(manifest_path.read_text("utf8"))
    if not isinstance(manifest, dict) or not manifest:
        raise ValueError("包清单格式错误")
    for name, expected in manifest.items():
        if (
            not isinstance(name, str)
            or "\\" in name
            or ":" in name
            or any(part in ("", ".", "..") for part in name.split("/"))
            or not isinstance(expected, str)
            or len(expected) != 64
            or any(ch not in "0123456789abcdef" for ch in expected)
        ):
            raise ValueError("包清单路径或摘要格式错误")
        candidate = (ROOT / name).resolve()
        if not candidate.is_relative_to(ROOT.resolve()) or not candidate.is_file():
            raise ValueError(f"包文件缺失或路径越界 {name}")
        actual = hashlib.sha256(candidate.read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"包文件摘要不匹配 {name}")
    actual_files = {
        p.relative_to(ROOT).as_posix()
        for folder in ("app", "runtime", "examples")
        for p in (ROOT / folder).rglob("*")
        if p.is_file()
    }
    if actual_files - manifest.keys():
        raise ValueError("包内出现未登记文件")
    return len(manifest)


def self_test():
    count = verify()
    import numpy
    import scipy
    import shapely
    from PySide6 import QtWidgets
    from PySide6 import __version__ as qt_version

    if qt_version != "6.12.1" or not QtWidgets.QApplication:
        raise ValueError("Qt 运行环境不符")

    from kelvinscope import __version__

    if sys.version_info[:2] != (3, 14):
        raise ValueError("运行时版本不符")
    if (numpy.__version__, scipy.__version__, shapely.__version__) != (
        "2.5.5",
        "1.18.1",
        "2.2.0",
    ):
        raise ValueError("依赖版本不符")
    project = ROOT / "examples/fem/KS-Layers/KS-Layers.eprj3"
    if not json.loads(project.read_text("utf8"))["profile"]["pcbs"]:
        raise ValueError("公开工程清单为空")
    from kelvinscope.dc import solve_project

    config = json.loads((ROOT / "examples/dc/bar.json").read_text("utf8"))
    result = solve_project(ROOT / "examples/fem/K01-Bar", config)
    if abs(result["levels"][-1]["r_ohm"] / 0.0005 - 1) > 0.02:
        raise ValueError("铜条解析式数值自检失败")
    print(
        f"SELF-TEST OK · KelvinScope {__version__} · CPython {sys.version.split()[0]} · {count} files"
    )


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        verify()
        if args == ["--self-test"]:
            self_test()
            return 0
        if args in (["--demo"], ["--demo", "--open"]):
            from tools_public_demo import run

            output = ROOT / "runs"
            result = run(ROOT / "examples", output)
            print(result)
            if "--open" in args:
                os.startfile(result / "index.html")
            return 0
        from kelvinscope.cli import main as cli

        return cli(args)
    except (
        OSError,
        ValueError,
        ImportError,
        RuntimeError,
        ArithmeticError,
        LookupError,
        TypeError,
    ) as error:
        print(f"KelvinScope 启动失败：{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
