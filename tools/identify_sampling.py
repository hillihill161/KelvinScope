"""核对已解析的单板工程与同版编辑器网表，生成待补材料、接触区与工况的候选配置。"""

import argparse
import json
from pathlib import Path

from kelvinscope.chains import candidate, identify
from kelvinscope.parser import loads


def read(path):
    return loads(path.read_text(encoding="utf-8-sig"))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("project", type=Path)
    cli.add_argument("netlists", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--compare", nargs=2, type=Path, metavar=("PROJECT", "NETLISTS"))
    args = cli.parse_args()
    found = identify(read(args.project), read(args.netlists))
    config = candidate(found)
    if found["errors"]:
        raise ValueError("主工程存在阻断项，请先核对诊断")
    if args.compare:
        config["comparison"] = identify(*map(read, args.compare))
    with args.output.open("x", encoding="utf8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    for ch in found["channels"]:
        print(ch["shunt"], ch["amp"], ch["name"], ch["polarity"], ch["ohm"], "Ω")
    print("请复核入口分配，补齐层叠、材料、接触区、网格与工况")


if __name__ == "__main__":
    main()
