"""可中断的本地 .eprj3 工程批量核验。"""

import json
import os
import tempfile
import time
from pathlib import Path

STAGES = "ABCDE"
STATES = (
    "PASS",
    "WARN",
    "BLOCKED",
    "UNSUPPORTED",
    "NEEDS_REVIEW",
    "ERROR",
    "TIMEOUT",
    "NOT_APPLICABLE",
    "NOT_RUN",
)


def arguments(sub):
    p = sub.add_parser("batch", help="按清单分阶段只读测试 development 组")
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("-o", "--output", type=Path, required=True)
    p.add_argument("--sample", action="append", help="精确样本编号，可重复")
    p.add_argument("--category", action="append", help="类别，可重复")
    p.add_argument(
        "--stage", choices=list(STAGES), default="E", help="执行到此阶段，含前置检查"
    )
    p.add_argument("--workers", type=int, choices=range(1, 5), default=1)
    p.add_argument("--timeout", type=float, default=300, help="单工程墙钟秒数")
    p.add_argument(
        "--max-memory-mib",
        type=float,
        default=None,
        help="单工程峰值工作集告警阈值（MiB），超限时记录 MEMORY_PRESSURE 诊断",
    )
    p.add_argument(
        "--large-pcb-mib",
        type=float,
        default=20.0,
        help="多并发下自动降为单并发的 PCB 文档总大小阈值（MiB），0 表示禁用",
    )
    p.add_argument(
        "--large-pcb-records",
        type=int,
        default=50000,
        help="多并发下自动降为单并发的 PCB 文档记录行数阈值，0 表示禁用",
    )
    p.add_argument("--resume", action="store_true")
    p.add_argument("--cancel-file", type=Path, help="检测到此文件后终止并保存")
    p.add_argument("--evidence", type=Path, help="独立标注、网表、工况和凭据索引")
    p.add_argument("--baseline", type=Path, help="先前批量结果 JSON，仅用于对照")


def save(path, data):
    # 只在同一目录内原子替换，保留上一次完整进度。
    raw = (
        data
        if isinstance(data, str)
        else json.dumps(data, ensure_ascii=False, allow_nan=False, indent=1)
    )
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(raw.encode("utf8"))
    try:
        for retry in range(7):
            try:
                os.replace(f.name, path)
                return
            except PermissionError:
                if retry == 6:
                    raise
                time.sleep(0.015 * 2**retry)
    finally:
        Path(f.name).unlink(missing_ok=True)


def read(path):
    from ..parser import loads

    return loads(path.read_text("utf-8-sig"))
