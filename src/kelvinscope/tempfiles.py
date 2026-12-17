"""仅管理本程序创建并带归属记录的工程临时副本。"""

import json
import shutil
import stat
import tempfile
import time
import warnings
from contextlib import contextmanager
from hashlib import file_digest
from pathlib import Path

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
        or data.get("schema") != "kelvinscope.temp.1"
        or data.get("directory") != str(folder)
    ):
        raise ValueError("临时副本归属记录不匹配")
    for child in folder.iterdir():
        if child.name not in ALLOWED or linked(child) or not child.is_file():
            raise ValueError(f"临时目录包含非预期内容，保留现场 {child.name}")
    if (
        not isinstance(data.get("source_sha256"), str)
        or len(data["source_sha256"]) != 64
        or any(c not in "0123456789abcdef" for c in data["source_sha256"])
    ):
        raise ValueError("临时副本摘要记录不完整")
    return folder, data


def cleanup(folder, *, attempts=3, delay=0.2):
    """有限重试精确目录。失败时保留可执行的处置记录。"""
    if type(attempts) is not int or attempts < 1 or delay < 0:
        raise ValueError("清理重试次数及等待时间非法")
    folder, data = validate(folder)
    failures = []
    for index in range(attempts):
        # 重试期间目录内容可能已改变，每一轮都重新检查归属和白名单。
        folder, _ = validate(folder)
        try:
            # 先移除数据库及其附属文件，最后移除归属记录。
            for child in folder.iterdir():
                if child.name != RECEIPT:
                    child.unlink()
            (folder / RECEIPT).unlink()
            folder.rmdir()
            return {"removed": True, "directory": str(folder), "attempts": index + 1}
        except OSError as error:
            failures.append(str(error))
            data.update(
                attempts=index + 1,
                errors=failures,
                remaining=sorted(p.name for p in folder.iterdir()),
            )
            hashes = {}
            for child in folder.iterdir():
                if child.name != RECEIPT:
                    try:
                        with child.open("rb") as stream:
                            hashes[child.name] = file_digest(
                                stream, "sha256"
                            ).hexdigest()
                    except OSError as read_error:
                        hashes[child.name] = {"error": str(read_error)}
            data["remaining_sha256"] = hashes
            (folder / RECEIPT).write_text(
                json.dumps(data, ensure_ascii=False, indent=2), "utf8"
            )
            if index + 1 < attempts:
                time.sleep(delay)
    return {
        "removed": False,
        "directory": str(folder),
        "attempts": attempts,
        "errors": failures,
    }


@contextmanager
def temporary_copy(entry, digest):
    folder = Path(tempfile.mkdtemp(prefix="kelvinscope-")).resolve()
    data = {
        "schema": "kelvinscope.temp.1",
        "directory": str(folder),
        "source_name": entry.name,
        "source_sha256": digest,
    }
    (folder / RECEIPT).write_text(
        json.dumps(data, ensure_ascii=False, indent=2), "utf8"
    )
    try:
        copy = folder / "source.eprj2"
        shutil.copyfile(entry, copy)
        with copy.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("复制时输入工程发生变化")
        yield copy
    finally:
        try:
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
                f'释放该副本后执行 kelvinscope cleanup-temp "{folder}"。仅清理此目录，原件不受影响。',
                RuntimeWarning,
                stacklevel=2,
            )
