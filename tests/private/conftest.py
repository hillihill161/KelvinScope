"""显式选择的历史回归需要完整的私有输入，缺件立即失败。"""

import os

import pytest

from tools.paths import private_root


def pytest_configure(config):
    configured = config.getoption("--private-data")
    if configured:
        os.environ["KELVINSCOPE_PRIVATE_DATA"] = configured
    if not os.environ.get("KELVINSCOPE_PRIVATE_DATA"):
        raise pytest.UsageError(
            "私有回归需要 --private-data <资料根目录> 或 KELVINSCOPE_PRIVATE_DATA"
        )
    root = private_root()
    required = [
        "outputs/EDA-test/ICE-BREATH-*/*.eprj3",
        "outputs/EDA-test/KelvinScope/ICE-*/*.eprj3",
        "outputs/EDA-test/KelvinScope/K03-dual.GTL",
        "outputs/EDA-test/intent.json",
        "FOC_1123_R02/*.eprj3",
        "KelvinScope/outputs/ice015/work-proof.json",
        "KelvinScope/outputs/stage03/config.json",
        "KelvinScope/outputs/stage03/five-questions/report.json",
        "KelvinScope/outputs/evidence/original-Gerber.zip",
        "KelvinScope/outputs/fem/evidence/editor.json",
        "KelvinScope/outputs/fem/evidence/L4-Gerber.zip",
    ]
    missing = [name for name in required if not any(root.glob(name))]
    if missing:
        raise pytest.UsageError("私有回归输入缺失\n" + "\n".join(missing))
