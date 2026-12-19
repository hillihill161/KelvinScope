"""从白名单源码与哈希锁定依赖构建隔离 Windows 演示包。"""

import argparse
import hashlib
import json
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"][
    "version"
]
CACHE = ROOT / ".work/foc-kit"
PREFIX = "KelvinScope-demo-win64-cp314/"
RUNTIME = {
    "python-3.14.7-embed-amd64.zip": "d297e5ff019966817ad8502465176139f2d3d840fa4ed84b13bed399a6ab1f15",
}
WHEELS = {
    "shiboken6-6.12.1-cp310-abi3-win_amd64.whl": "2f1946526681a6b18c5cb9bc3dd40c30d1eb1e074d5ae092ab05ecdd9b50b8ff",
    "pyside6_essentials-6.12.1-cp310-abi3-win_amd64.whl": "b5b31abbf2d5c64e8b756d81b198744ef62b0a3c47f0e33ca87523fdd369a9ea",
    "numpy-2.5.5-cp314-cp314-win_amd64.whl": "20145b11776d2f7570cd61351b156a51d3a341822282095baa819d87272bc710",
    "scipy-1.18.1-cp314-cp314-win_amd64.whl": "78a0d7c918e74a232394117160e7e3db503377572a45bcef8826e4ab8a35feba",
    "shapely-2.2.0-cp314-cp314-win_amd64.whl": "48dd1d961391f314ab7fa8812c86ca2a727bee2bdca1478730eacaea007da18e",
}
ALLOW = (
    "shiboken6",
    "shiboken6-6.12.1.dist-info",
    "PySide6",
    "pyside6_essentials-6.12.1.dist-info",
    "numpy",
    "numpy.libs",
    "scipy",
    "scipy.libs",
    "shapely",
    "shapely.libs",
    "numpy-2.5.5.dist-info",
    "scipy-1.18.1.dist-info",
    "shapely-2.2.0.dist-info",
    "kelvinscope",
    f"kelvinscope-{VERSION}.dist-info",
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def proof_bound_eprj3(examples_root):
    """识别已通过完整 analyze + read_proof 契约绑定合法 pour-proof.json 的 .eprj3 入口。"""
    from kelvinscope.api import analyze
    from kelvinscope.parser import read_project
    from kelvinscope.proof import digest as proof_digest

    examples_root = Path(examples_root).resolve()
    candidates = {}
    for proof_file in sorted(examples_root.rglob("pour-proof.json")):
        if not proof_file.is_file():
            continue
        try:
            payload = json.loads(proof_file.read_bytes().decode("utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        copy = dict(payload)
        checksum = copy.pop("checksum", None)
        input_sha = copy.get("input_sha256")
        if (
            isinstance(checksum, str)
            and isinstance(input_sha, str)
            and checksum == proof_digest(copy)
        ):
            candidates.setdefault(input_sha, []).append(proof_file)
    if not candidates:
        return set()
    bound = set()
    for entry in sorted(examples_root.rglob("*.eprj3")):
        if not entry.is_file():
            continue
        project, _ = read_project(entry)
        proof_files = candidates.get(proof_digest(project["files"]), ())
        for proof_file in proof_files:
            result = analyze(entry, pour_proof=proof_file)
            if (
                len(result["pcbs"]) == 1
                and not result["pcbs"][0]["blocked"]
                and result["pcbs"][0].get("pour_proof")
            ):
                bound.add(entry.resolve())
                break
    return bound


def example_file_bytes(path, bound_eprj3):
    path = Path(path)
    if path.suffix == ".eprj3" and path.resolve() not in bound_eprj3:
        obj = json.loads(path.read_bytes())
        for key in ("owner_uuid", "creator_uuid", "modifier_uuid"):
            obj.pop(key, None)
        return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf8")
    return path.read_bytes()


def pack_examples(archive, manifest, examples_root):
    examples_root = Path(examples_root).resolve()
    bound_eprj3 = proof_bound_eprj3(examples_root)
    for path in sorted(examples_root.rglob("*")):
        if (
            path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix not in (".pyc", ".pyo")
        ):
            rel = path.relative_to(examples_root).as_posix()
            data = example_file_bytes(path, bound_eprj3)
            add_file(archive, manifest, "examples/" + rel, data)


def add_file(archive, manifest, name, data):
    name = name.replace("\\", "/")
    if ":" in name or any(part in ("", ".", "..") for part in name.split("/")):
        raise ValueError(f"不安全归档路径 {name}")
    if name in manifest or name == "manifest.sha256.json":
        raise ValueError(f"重复归档路径 {name}")
    archive.writestr(
        PREFIX + name, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6
    )
    manifest[name] = digest(data)


def build(target, cache=CACHE, wheelhouse=None, project_wheel=None):
    cache = Path(cache).resolve()
    wheelhouse = Path(wheelhouse).resolve() if wheelhouse else cache / "wheels"
    for name, expected in RUNTIME.items():
        if digest((cache / name).read_bytes()) != expected:
            raise ValueError(f"CPython embedded runtime hash mismatch: {name}")
    for name, expected in WHEELS.items():
        if digest((wheelhouse / name).read_bytes()) != expected:
            raise ValueError(f"runtime wheel hash mismatch: {name}")
    target = Path(target).resolve()
    if project_wheel is None:
        raise ValueError("需要显式提供本轮构建的项目 wheel")
    project_wheel = Path(project_wheel).resolve()
    if project_wheel.name != f"kelvinscope-{VERSION}-py3-none-any.whl":
        raise ValueError("项目 wheel 身份不符")
    if target.exists():
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    manifest = {}
    with zipfile.ZipFile(
        target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as out:
        with zipfile.ZipFile(cache / next(iter(RUNTIME))) as runtime:
            for info in runtime.infolist():
                if info.is_dir() or info.filename == "python314._pth":
                    continue
                add_file(out, manifest, "runtime/" + info.filename, runtime.read(info))
        for wheel_name in WHEELS:
            with zipfile.ZipFile(wheelhouse / wheel_name) as wheel:
                for info in wheel.infolist():
                    if info.is_dir():
                        continue
                    top = info.filename.split("/", 1)[0]
                    if top in ALLOW:
                        add_file(
                            out,
                            manifest,
                            "runtime/vendor/" + info.filename,
                            wheel.read(info),
                        )
        add_file(
            out,
            manifest,
            "runtime/python314._pth",
            b"python314.zip\r\n.\r\nvendor\r\n..\\app\r\n",
        )
        for relative in (
            "launcher.py",
            "requirements-runtime.lock",
            "THIRD-PARTY-NOTICES.md",
        ):
            data = (ROOT / "portable" / relative).read_bytes()
            add_file(out, manifest, "app/" + relative, data)
        add_file(
            out,
            manifest,
            "app/tools_public_demo.py",
            (ROOT / "tools/public_demo.py").read_bytes(),
        )
        with zipfile.ZipFile(project_wheel) as wheel:
            for info in wheel.infolist():
                if not info.is_dir():
                    if info.filename.split("/", 1)[0] not in (
                        "kelvinscope",
                        f"kelvinscope-{VERSION}.dist-info",
                    ):
                        raise ValueError(f"项目 wheel 包含非白名单文件 {info.filename}")
                    add_file(out, manifest, "app/" + info.filename, wheel.read(info))
        add_file(out, manifest, "LICENSE", (ROOT / "LICENSE").read_bytes())
        add_file(
            out,
            manifest,
            "桌面使用说明.md",
            (ROOT / "docs/桌面使用说明.md").read_bytes(),
        )
        add_file(out, manifest, "批量核验.md", (ROOT / "docs/批量核验.md").read_bytes())
        pack_examples(out, manifest, ROOT / "examples")
        for filename, text in {
            "KelvinScope.cmd": '@echo off\r\nsetlocal\r\ncd /d "%~dp0"\r\nstart "" "%~dp0runtime\\pythonw.exe" -B -X utf8 -m kelvinscope.gui %*\r\n',
            "RUN-DEMO.cmd": '@echo off\r\nsetlocal\r\ncd /d "%~dp0"\r\nset PYTHONHOME=\r\nset PYTHONPATH=\r\nset PYTHONUSERBASE=\r\n"%~dp0runtime\\python.exe" -B -X utf8 "%~dp0app\\launcher.py" --demo --open\r\nif errorlevel 1 pause\r\n',
            "RUN-CLI.cmd": '@echo off\r\nsetlocal\r\ncd /d "%~dp0"\r\nset PYTHONHOME=\r\nset PYTHONPATH=\r\nset PYTHONUSERBASE=\r\n"%~dp0runtime\\python.exe" -B -X utf8 "%~dp0app\\launcher.py" %*\r\n',
            "SELF-TEST.cmd": '@echo off\r\nsetlocal\r\ncd /d "%~dp0"\r\nset PYTHONHOME=\r\nset PYTHONPATH=\r\nset PYTHONUSERBASE=\r\n"%~dp0runtime\\python.exe" -B -X utf8 "%~dp0app\\launcher.py" --self-test\r\n',
            "README.txt": f"KelvinScope {VERSION} · 解压到可写目录后，双击 KelvinScope.cmd 进入桌面工作区。F1 查看说明，RUN-DEMO.cmd 可另行生成公开示例报告。仅支持 Windows x64，内含 CPython 3.14 与运行依赖。可双击 SELF-TEST.cmd 做文件完整性和数值自检。使用 RUN-CLI.cmd 调用 KelvinScope CLI。\r\n结果存入 runs/demo-*。合成案例及随附 MIT 公开示范工程均不含实板物理测量校准，不代表可投产设计。KelvinScope 本体采用 MIT 许可证（见 LICENSE），内置运行时、第三方依赖与示范工程许可见 app/THIRD-PARTY-NOTICES.md。\r\n",
        }.items():
            add_file(out, manifest, filename, text.encode("utf8"))
        out.writestr(
            PREFIX + "manifest.sha256.json",
            (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf8"),
        )
    with zipfile.ZipFile(target) as result:
        bad = result.testzip()
        if bad:
            target.unlink(missing_ok=True)
            raise ValueError(f"ZIP CRC failure {bad}")
    return target, digest(target.read_bytes()), len(manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("target", type=Path)
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--wheelhouse", type=Path)
    parser.add_argument("--project-wheel", type=Path, required=True)
    args = parser.parse_args()
    print(*build(args.target, args.cache, args.wheelhouse, args.project_wheel))
