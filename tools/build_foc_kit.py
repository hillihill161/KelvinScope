"""从已核对的嵌入式 CPython 和 Windows wheels 重建便携包，不复制本机虚拟环境。"""

import argparse
import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT.parent
PREFIX = "KelvinScope-0.3.0/"
INPUTS = {
    "python-3.14.7-embed-amd64.zip": "d297e5ff019966817ad8502465176139f2d3d840fa4ed84b13bed399a6ab1f15",
    "wheels/numpy-2.5.5-cp314-cp314-win_amd64.whl": "20145b11776d2f7570cd61351b156a51d3a341822282095baa819d87272bc710",
    "wheels/shapely-2.2.0-cp314-cp314-win_amd64.whl": "48dd1d961391f314ab7fa8812c86ca2a727bee2bdca1478730eacaea007da18e",
    "wheels/scipy-1.18.1-cp314-cp314-win_amd64.whl": "78a0d7c918e74a232394117160e7e3db503377572a45bcef8826e4ab8a35feba",
    "wheels/gerbonara-1.6.3-py3-none-any.whl": "fccf782acdc98e80e3a418b7ed57d35c4f6ac7a8bc5e5d3ddc48bdd870919be2",
}


def build(cache, target):
    for name, expected in INPUTS.items():
        if hashlib.sha256((cache / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"依赖校验失败 {name}")
    entries = {}
    with ZipFile(target, "x", ZIP_DEFLATED, compresslevel=6) as out:

        def add(name, data):
            if name in entries or name.startswith("/") or ".." in name.split("/"):
                raise ValueError(name)
            out.writestr(PREFIX + name, data)
            entries[name] = hashlib.sha256(data).hexdigest()

        for filename in INPUTS:
            wheel = filename.endswith(".whl")
            with ZipFile(cache / filename) as z:
                for item in z.infolist():
                    if item.is_dir() or item.filename == "python314._pth":
                        continue
                    add(
                        ("runtime/vendor/" if wheel else "runtime/") + item.filename,
                        z.read(item),
                    )
        add(
            "runtime/python314._pth",
            b"python314.zip\r\n.\r\nvendor\r\n../KelvinScope/src\r\n../KelvinScope\r\n",
        )
        for path in sorted((PROJECT / "portable").iterdir()):
            if not path.is_file():
                continue
            enc = "ascii" if path.suffix == ".cmd" else "utf-8-sig"
            add(path.name, path.read_text("utf-8").replace("\n", "\r\n").encode(enc))
        folders = [
            "KelvinScope/src/kelvinscope",
            "KelvinScope/docs",
            "KelvinScope/tests",
            "KelvinScope/examples",
            "KelvinScope/outputs/555",
            "KelvinScope/outputs/controlled",
            "KelvinScope/outputs/dc",
            "KelvinScope/outputs/fem",
            "KelvinScope/outputs/evidence",
            "KelvinScope/tools",
            "KelvinScope/portable",
            "outputs/EDA-test",
        ]
        files = [
            ROOT / f
            for f in (
                "KelvinScope/README.md",
                "KelvinScope/pyproject.toml",
                "KelvinScope/.gitignore",
                "问题与解决记录.md",
                "文档归档/KelvinScope-板级电流采样误差分析与取样点优化.md",
                "文档归档/oshwhub-ai-hardware-tool-ecosystem.md",
            )
        ]
        for folder in folders:
            files.extend((ROOT / folder).rglob("*"))
        for path in sorted(files):
            if path.is_dir() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            if not path.resolve().is_relative_to(ROOT) or path.is_symlink():
                raise ValueError(path)
            add(path.relative_to(ROOT).as_posix(), path.read_bytes())
        runtime = "CPython 3.14.7 embedded Windows x64\nhttps://www.python.org/ftp/python/3.14.7/python-3.14.7-embed-amd64.zip\n"
        runtime += "NumPy 2.5.5, Shapely 2.2.0, SciPy 1.18.1 and Gerbonara 1.6.3 wheels from PyPI, extracted under vendor/.\n"
        runtime += "Only Gerbonara's Gerber parser is used, without the web server or CLI extras.\n"
        runtime += "Original notices: LICENSE.txt, vendor/*.dist-info/, vendor/*.dist-info/licenses/\n"
        runtime += "Gerbonara: https://git.jaseg.de/gerbonara.git Apache License 2.0 (see ../KelvinScope/tools/LICENSE.APACHE)\n"
        runtime += "python314._pth loads the local standard library, vendor directory, KelvinScope/src and KelvinScope for verification tools.\n\n"
        runtime += "".join(f"{digest}  {name}\n" for name, digest in INPUTS.items())
        add("runtime/SOURCES.txt", runtime.encode("ascii"))
        add(
            "SHA256SUMS.txt",
            "".join(
                f"{sha}  {name}\n" for name, sha in sorted(entries.items())
            ).encode(),
        )
    with ZipFile(target) as z:
        bad = z.testzip()
        if bad:
            raise ValueError(f"CRC 校验失败 {bad}")
    checksum = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_suffix(".zip.sha256").write_text(
        f"{checksum}  {target.name}\n", encoding="ascii"
    )
    print(target, target.stat().st_size, len(entries), checksum)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, default=PROJECT / ".work/foc-kit")
    p.add_argument(
        "--output", type=Path, default=ROOT / "outputs/KelvinScope-0.3.0-win64.zip"
    )
    args = p.parse_args()
    build(args.cache, args.output)
