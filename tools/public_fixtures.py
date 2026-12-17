"""公开回归固定使用随源码交付的输入。"""

from pathlib import Path

from tools.check_optimization import check_window as _check_window

ROOT = Path(__file__).resolve().parents[1]
TEST = CARDS = ROOT / "examples/fem/KS-Layers"


def check_window():
    return _check_window(CARDS)
