"""从显式文件白名单创建源码候选包。"""

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_ROOT_FILES = (
    "LICENSE",
    "README.md",
    "KelvinScope.cmd",
    "docs/桌面使用说明.md",
    "docs/稳态电热建模.md",
    "docs/批量核验.md",
    "CHANGELOG.md",
    "pyproject.toml",
    ".gitattributes",
    ".gitignore",
    "requirements-win-amd64-cp314.lock",
    "requirements-build.lock",
    "requirements-lint.lock",
    "docs/交付与复现.md",
    "portable/launcher.py",
    "portable/requirements-runtime.lock",
    "portable/THIRD-PARTY-NOTICES.md",
    "tools/LICENSE.APACHE",
    ".github/workflows/ci.yml",
)

# `tools/` 中保留了历史脚本、私板复核脚本和浏览器临时工具。
# 发布清单必须逐项列出公开复现、CI、公开演示及公开测试实际使用的文件，
# 不能用扩展名递归扫描把这些文件重新带入源码包。
TOOLS_FILES = (
    "tools/__init__.py",
    "tools/benchmark.py",
    "tools/benchmark_cases.json",
    "tools/benchmark_schema.json",
    "tools/build_portable.py",
    "tools/build_source.py",
    "tools/check_comparison_ui.py",
    "tools/check_fem.py",
    "tools/check_optimization.py",
    "tools/check_response.py",
    "tools/contact_sensitivity.py",
    "tools/dc_overview.html",
    "tools/editor.js",
    "tools/editor.py",
    "tools/fem_overview.html",
    "tools/make_revision_example.py",
    "tools/paths.py",
    "tools/public_demo.py",
    "tools/public_fixtures.py",
    "tools/verify_pours.py",
)
FILES = (*_ROOT_FILES, *TOOLS_FILES)
TREES = {
    "src/kelvinscope": {".py", ".html", ".js"},
    "tests/unit": {".py"},
    "tests/integration": {".py"},
    "examples": {".json", ".eprj3", ".epcb2", ".esch2", ".ecfg", ".epan2", ".md"},
}


def collect(root=ROOT):
    root = Path(root).resolve()
    repository_workflow = root.parent / ".github/workflows/kelvinscope.yml"
    bundled_workflow = root / ".github/workflows/ci.yml"
    if (
        (root.parent / ".git").exists()
        and repository_workflow.is_file()
        and repository_workflow.read_bytes() != bundled_workflow.read_bytes()
    ):
        raise ValueError("仓库工作流与独立源码包工作流不一致")
    names = {"tests/conftest.py", *FILES}
    for directory, suffixes in TREES.items():
        for path in (root / directory).rglob("*"):
            if path.is_symlink():
                raise ValueError(f"源码白名单内存在链接 {path}")
            if path.is_file() and path.suffix in suffixes:
                names.add(path.relative_to(root).as_posix())
    result = {}
    for name in sorted(names):
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError(f"源码路径越界或链接 {name}")
        if not path.is_file():
            raise FileNotFoundError(path)
        result[name] = path.read_bytes()
    return result


def build(target, root=ROOT):
    target = Path(target).resolve()
    files = collect(root)
    manifest = {
        name: hashlib.sha256(data).hexdigest() for name, data in files.items()
    }
    files["manifest.sha256.json"] = (
        json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    ).encode("utf8")
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo("KelvinScope/" + name, (2026, 12, 17, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    with zipfile.ZipFile(target) as archive:
        if archive.testzip():
            raise ValueError("源码 ZIP CRC 校验失败")
    return target, hashlib.sha256(target.read_bytes()).hexdigest(), len(manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成本地源码候选包")
    parser.add_argument("target", type=Path)
    print(*build(parser.parse_args().target))
