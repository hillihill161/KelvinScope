"""仅管理本程序创建并带归属记录的工程临时副本。"""

import json
import os
import re
import shutil
import stat
import tempfile
import time
import warnings
from contextlib import contextmanager
from hashlib import file_digest
from pathlib import Path

from .locks import holders

RECEIPT = "cleanup-receipt.json"
ALLOWED = {
    RECEIPT,
    "source.eprj2",
    "source.eprj2-wal",
    "source.eprj2-shm",
    "source.eprj2-journal",
}


def linked(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def identity(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def validate(folder):
    folder = Path(folder).absolute()
    if linked(folder) or not folder.name.startswith("kelvinscope-"):
        raise ValueError("目标不是 KelvinScope 临时副本目录")
    folder = folder.resolve(strict=True)
    receipt = folder / RECEIPT
    if linked(receipt):
        raise ValueError("清理记录不可为链接")
    data = json.loads(receipt.read_text("utf8"))
    if (
        not isinstance(data, dict)
        or data.get("schema") not in ("kelvinscope.temp.1", "kelvinscope.temp.2")
        or data.get("directory") != str(folder)
    ):
        raise ValueError("临时副本归属记录不匹配")
    for child in folder.iterdir():
        if (child.name not in ALLOWED or linked(child) or not child.is_file()
                or child.stat().st_nlink != 1):
            raise ValueError(f"临时目录包含非预期内容，保留现场 {child.name}")
    if (folder.parent != Path(tempfile.gettempdir()).resolve()
            or not re.fullmatch(r"kelvinscope-[a-z0-9_]{8}", folder.name)
            or not isinstance(data.get("source_name"), str)
            or Path(data["source_name"]).suffix.lower() != ".eprj2"):
        raise ValueError("非预期的临时根目录、名称或来源，保留现场")
    if data["schema"] == "kelvinscope.temp.2":
        if data.get("folder_id") != identity(folder):
            raise ValueError("临时目录已被替换")
        copy = folder / "source.eprj2"
        if copy.exists() and data.get("copy_id") != identity(copy):
            raise ValueError("临时数据库已被替换")
    if (
        not isinstance(data.get("source_sha256"), str)
        or len(data["source_sha256"]) != 64
        or any(c not in "0123456789abcdef" for c in data["source_sha256"])
    ):
        raise ValueError("临时副本摘要记录不完整")
    return folder, data


def snapshot(folder):
    hashes = {}
    for path in folder.iterdir():
        if path.name == RECEIPT:
            continue
        if path.name not in ALLOWED or linked(path) or path.stat().st_nlink != 1:
            raise ValueError("临时目录出现非预期内容")
        with path.open("rb") as stream:
            hashes[path.name] = file_digest(stream, "sha256").hexdigest()
    return hashes


def persist(folder, data):
    receipt = folder / RECEIPT
    if linked(receipt) or receipt.stat().st_nlink != 1:
        raise ValueError("清理记录不可为链接")
    # A failed update must not truncate the previous recovery record.
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
        stream.write(json.dumps(data, ensure_ascii=False, indent=2).encode("utf8"))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, receipt)


def cleanup(folder, *, attempts=3, delay=0.2):
    """有限重试精确目录。失败时保留可执行的处置记录。"""
    if type(attempts) is not int or attempts < 1 or delay < 0:
        raise ValueError("清理重试次数及等待时间非法")
    folder, data = validate(folder)
    hashes = data.get("remaining_sha256", {"source.eprj2": data["source_sha256"]})
    if not isinstance(hashes, dict) or not hashes.keys() <= ALLOWED - {RECEIPT}:
        raise ValueError("残留文件摘要记录无效")
    expected = hashes.copy()
    failures = []
    for index in range(attempts):
        # 重试期间目录内容可能已改变，每一轮都重新检查归属和白名单。
        folder, fresh = validate(folder)
        if fresh != data or snapshot(folder) != expected:
            raise ValueError("清理记录或残留文件摘要已变化，保留现场")
        try:
            # 先尝试主文件。主文件被占用时不动 WAL 和其他附属文件。
            for name in sorted(expected):
                if snapshot(folder) != expected:
                    raise ValueError("删除前残留文件摘要已变化，保留现场")
                (folder / name).unlink()
                del expected[name]
            if snapshot(folder):
                raise ValueError("临时目录出现非预期内容")
            (folder / RECEIPT).unlink()
            folder.rmdir()
            return {"removed": True, "directory": str(folder), "attempts": index + 1}
        except OSError as error:
            failures.append(str(error))
            validate(folder)
            if snapshot(folder) != expected:
                raise ValueError("残留文件摘要已变化，保留现场") from error
            data.update(
                attempts=index + 1,
                errors=failures,
                remaining=sorted(p.name for p in folder.iterdir()),
                remaining_sha256=expected.copy(),
            )
            if index + 1 == attempts:
                data["holders"] = {name: holders(folder / name) for name in expected}
            persist(folder, data)
            if index + 1 < attempts:
                time.sleep(delay * (index + 1))
    return {
        "removed": False,
        "directory": str(folder),
        "attempts": attempts,
        "errors": failures,
        "holders": data.get("holders", {}),
    }


@contextmanager
def temporary_copy(entry, digest):
    folder = Path(tempfile.mkdtemp(prefix="kelvinscope-")).resolve()
    data = {
        "schema": "kelvinscope.temp.2",
        "directory": str(folder),
        "folder_id": identity(folder),
        "source_name": entry.name,
        "source_sha256": digest,
    }
    (folder / RECEIPT).write_text(
        json.dumps(data, ensure_ascii=False, indent=2), "utf8"
    )
    verified = False
    try:
        copy = folder / "source.eprj2"
        shutil.copyfile(entry, copy)
        with copy.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("复制时输入工程发生变化")
        data["copy_id"] = identity(copy)
        persist(folder, data)
        verified = True
        yield copy
    finally:
        try:
            # Only the owning context can seal the post-editor database. A
            # recovery invocation must never accept a newly computed digest.
            _, receipt = validate(folder)
            if not verified or receipt != data:
                raise ValueError("初始副本或归属记录未通过校验")
            if not copy.exists():
                raise ValueError("临时数据库缺失")
            data["remaining_sha256"] = snapshot(folder)
            persist(folder, data)
            result = cleanup(folder)
        except (OSError, ValueError, TypeError) as error:
            # 归属检查或记录写入失败也必须保留主流程的原始异常。
            warnings.warn(
                f"临时工程清理失败，保留现场 {folder}，原因 {error}。"
                "请检查清理记录和文件归属，勿批量删除其他临时目录。",
                RuntimeWarning,
                stacklevel=2,
            )
            result = None
        if result is not None and not result["removed"]:
            warnings.warn(
                f"临时工程副本仍被占用，已重试 {result['attempts']} 次。归属及错误记录在 {folder / RECEIPT}。"
                f"文件占用查询结果 {result['holders']}。"
                f'释放该副本后执行 kelvinscope cleanup-temp "{folder}"。仅清理此目录，原件不受影响。',
                RuntimeWarning,
                stacklevel=2,
            )
