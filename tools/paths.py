"""私有历史回归的数据位置必须由调用者显式指定。"""

import os
from pathlib import Path


def private_root():
    value = os.environ.get("KELVINSCOPE_PRIVATE_DATA")
    if value:
        return Path(value).expanduser().resolve()
    # 公开模块可以导入独立验算函数，但不会自动寻找开发机相邻目录。
    return Path(__file__).resolve().parents[1] / ".private-data-not-configured"
