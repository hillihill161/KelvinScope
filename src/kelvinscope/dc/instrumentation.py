"""低侵入式的求解阶段计时。未启用采集时不创建测量记录。"""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

_ACTIVE = ContextVar("kelvinscope_benchmark_recorder", default=None)


class Recorder:
    """保存阶段累计值和调用计数，供基准工具使用。"""

    def __init__(self):
        self.seconds = defaultdict(float)
        self.calls = Counter()

    def add_seconds(self, name, value):
        self.seconds[name] += float(value)
        self.calls[f"{name}_calls"] += 1

    def count(self, name, amount=1):
        self.calls[name] += int(amount)

    def snapshot(self):
        return {
            "stage_seconds": dict(sorted(self.seconds.items())),
            "operation_counts": dict(sorted(self.calls.items())),
        }


@contextmanager
def collect(recorder):
    token = _ACTIVE.set(recorder)
    try:
        yield recorder
    finally:
        _ACTIVE.reset(token)


def begin(name):
    """返回可选计时令牌，避免未启用基准时读取时钟。"""
    recorder = _ACTIVE.get()
    return (recorder, name, perf_counter()) if recorder is not None else None


def end(token):
    if token is not None:
        recorder, name, started = token
        recorder.add_seconds(name, perf_counter() - started)


@contextmanager
def stage(name):
    token = begin(name)
    try:
        yield
    finally:
        end(token)


def count(name, amount=1):
    recorder = _ACTIVE.get()
    if recorder is not None:
        recorder.count(name, amount)


def to_list(array):
    """将 NumPy 输出转换为 JSON 结构并单独累计 `.tolist()` 阶段。"""
    token = begin("tolist_serialization")
    try:
        return array.tolist()
    finally:
        end(token)


class TimedFactor:
    """在不更改 SuperLU 结果的前提下单独计时实际 RHS 回代。"""

    def __init__(self, factor):
        self._factor = factor

    def solve(self, rhs, *args, **kwargs):
        import numpy as np

        count("factor_solve_calls")
        count("right_hand_sides", 1 if np.ndim(rhs) < 2 else np.shape(rhs)[1])
        with stage("triangular_solve"):
            return self._factor.solve(rhs, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._factor, name)


def factorize(factorizer, matrix):
    count("matrix_factorizations")
    with stage("matrix_factorization"):
        factor = factorizer(matrix)
    return TimedFactor(factor)
