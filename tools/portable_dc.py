"""Windows 便携版入口。无参数复算六组基准，有参数求解用户指定的工况。"""

import json
import platform
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from kelvinscope import __version__

ROOT = Path(__file__).resolve().parents[2]


def package(folder):
    target = folder.with_suffix(".zip")
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED, compresslevel=5) as z:
        for f in sorted(folder.rglob("*")):
            if (
                f.is_file()
                and f.resolve().is_relative_to(folder)
                and not f.is_symlink()
            ):
                z.write(f, f.relative_to(folder).as_posix())
    with zipfile.ZipFile(target) as z:
        if z.testzip() is not None:
            raise OSError("回传包校验失败")
    return target


def main():
    fem_demo = sys.argv[1:] == ["--fem"]
    paths = [] if fem_demo else [Path(p).resolve() for p in sys.argv[1:]]
    if len(paths) == 1:
        missing = (
            "工程入口 .eprj3"
            if paths[0].suffix.lower() == ".json"
            else "直流工况 .json"
        )
        extra = input(f"请拖入{missing}并回车，空行取消\n").strip().strip('"')
        if not extra:
            return 0
        paths.append(Path(extra).resolve())
    root = (ROOT / "results").resolve()
    if paths:
        if len(paths) != 2 or sum(p.suffix.lower() == ".json" for p in paths) != 1:
            print("请同时提供一个工程和一个直流工况 JSON，或不传参数复跑样例。")
            return 2
        project, config = sorted(paths, key=lambda p: p.suffix.lower() == ".json")
        if root.is_relative_to(project if project.is_dir() else project.parent):
            print("请将便携包放在输入工程之外。")
            return 2
        kind = "custom"
    else:
        kind = "fem" if fem_demo else "demo"
    now = datetime.now().astimezone()
    name = f"DC-{kind}-{now:%Y%m%d-%H%M%S}-{uuid4().hex[:6]}"
    dest = root / name
    root.mkdir(parents=True, exist_ok=True)
    args = [sys.executable, "-I", "-B", "-X", "utf8"]
    if paths:
        args += [
            "-m",
            "kelvinscope.cli",
            "solve",
            str(project),
            "--config",
            str(config),
            "-o",
            str(dest),
        ]
        print("正在只读求解", project.name, "·", config.name, flush=True)
    elif fem_demo:
        args += ["-m", "tools.check_fem", "--rerun", "--results", str(dest)]
        print(
            "正在求解四层试片、斜铜条、圆环、圆弧走线和 555 地网，并独立复核。",
            flush=True,
        )
    else:
        args += [
            str(Path(__file__).with_name("check_dc.py")),
            "--rerun",
            "--results",
            str(dest),
        ]
        print(
            "正在重算六组样例并执行 Gerber、有限元和电流守恒复核，请稍候。", flush=True
        )
    proc = subprocess.run(
        args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False
    )
    dest.mkdir(exist_ok=True)
    (dest / "run.log").write_bytes(proc.stdout)
    report = dest / ("dc.html" if paths else "index.html")
    code = proc.returncode
    if not code and not report.is_file():
        code = 2
    meta = {
        "mode": kind,
        "version": __version__,
        "python": platform.python_version(),
        "started": now.isoformat(),
        "finished": datetime.now().astimezone().isoformat(),
        "exit_code": code,
    }
    if paths:
        meta.update(project=project.name, config=config.name)
    (dest / "run.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf8"
    )
    target = package(dest)
    if code or paths:
        print(proc.stdout.decode("utf8", "replace")[-2000:])
    if code:
        print("本次需复核或已阻断，请保留日志与结果包。")
    elif paths:
        print("求解完成。")
    elif fem_demo:
        print("PASS  五组有限元工况复核通过。")
    else:
        print("PASS  四组数值复核通过，两组异常按预期拒算。")
    if report.exists():
        print("打开报告", report)
    print("本次回传包", target)
    print("结果仅保存在本机，包含设计数据。")
    return code


if __name__ == "__main__":
    sys.exit(main())
