"""读取单板工程副本的原理图、PCB 双网表，仅作本地交叉核验。"""

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from kelvinscope.legacy import (
    call,
    checksum,
    editor_session,
    executable,
    require,
    stable_digest,
)
from kelvinscope.parser import check_output, project_entry


def read(entry):
    exe = executable()
    info = call(exe, "doctor")
    mode = call(exe, "mode", "query")["mode"]
    require(
        info["connected"]
        and info["versionMatch"]
        and mode in {"HALF_OFFLINE", "OFFLINE"},
        "检查客户端与本地模式",
    )

    def hashes(path):
        if path.suffix.lower() == ".eprj2":
            return {entry.name: stable_digest(path)}
        return {
            p.relative_to(path.parent).as_posix(): checksum(p)
            for p in path.parent.rglob("*")
            if p.is_file()
        }

    before = hashes(entry)
    tmp = tempfile.TemporaryDirectory(prefix="ks-net-", ignore_cleanup_errors=True)
    try:
        with tmp as root:
            copy = Path(root).resolve() / "board" / entry.name
            if entry.suffix.lower() == ".eprj2":
                copy.parent.mkdir()
                shutil.copyfile(entry, copy)
            else:
                shutil.copytree(entry.parent, copy.parent)
            require(hashes(copy) == before, "副本摘要不匹配")
            with editor_session(exe, copy) as sid:
                result = call(
                    exe,
                    "invoke",
                    "--session",
                    sid,
                    "--timeout",
                    "135000",
                    "--code-file",
                    Path(__file__).with_suffix(".js").resolve().as_posix(),
                    "--args",
                    json.dumps({"path": copy.as_posix()}),
                )
            require(hashes(entry) == before, "采集期间原件变化")
            require(
                result.get("uuid") and result.get("pages") and result.get("version"),
                "缺少文档身份",
            )
            for side in ("schematic", "pcb"):
                result[side] = json.loads(result[side])
                require(result[side], "空网表")
            return dict(result, files=before, client=info, mode=mode, closed=sid)
    finally:
        if Path(tmp.name).exists():
            print("Windows 保留临时副本", tmp.name)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("path", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    entry = project_entry(args.path).resolve()
    check_output(entry, args.output.parent)
    if args.output.exists():
        raise FileExistsError(args.output)
    result = read(entry)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(args.output, result["uuid"], result["closed"], "closed")
