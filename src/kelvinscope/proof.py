"""副本重铺凭据。离线端只读本机验证缓存或调用者明确指定的可信文件。"""

import json
import os
from hashlib import sha256
from pathlib import Path

from .parser import loads, number

METHOD = "kelvinscope/rebuild-cam/1"


def digest(value):
    return sha256(
        json.dumps(
            value, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def proof_path(project, uuid):
    home = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".cache"))
    return home / "KelvinScope" / "pours" / (digest([project["files"], uuid]) + ".json")


def source_fills(doc, *, allow_missing=False):
    """只取现行父边界，保留运算顺序。API 中没有稳定的填充子项 ID。"""
    cache = {r.parts(2)[0]: r for r in doc.active("POURED")}
    result = {}
    for r in doc.active("POUR"):
        if allow_missing and r.id not in cache:
            continue
        data = cache[r.id].data
        if (
            data.get("invalid", False) is not False
            or data.get("isValid", True) is not True
        ):
            raise ValueError("明确失效的缓存")
        result[r.id] = {
            "layer": r.data["layerId"],
            "fill": [
                {k: item[k] for k in ("path", "fill", "strokeWidth")}
                for item in data["pourFill"]
            ],
        }
    return result


def read_proof(project, doc, stack, path=None):
    """凭据必须由可信的本地验证工具生成。文件校验用于检测版本漂移，非数字签名。"""
    if project.get("format") == "eprj2":
        if path is not None:
            raise ValueError("当前重铺凭据只适用于 .eprj3，不能用于 .eprj2 快照")
        return {}, None
    target = Path(path) if path is not None else proof_path(project, doc.id)
    if path is None and not target.is_file():
        return {}, None
    raw = target.read_bytes()
    proof = loads(raw.decode("utf-8-sig"))
    if not isinstance(proof, dict):
        raise TypeError("重铺凭据必须是 JSON 对象")
    checksum = proof.pop("checksum", None)
    if checksum != digest(proof):
        raise ValueError("重铺凭据内容校验失败")
    if (
        proof["method"] != METHOD
        or proof["input_sha256"] != digest(project["files"])
        or proof["pcb"] != doc.id
        or proof["edit_version"] != doc.head.get("editVersion")
        or proof["edit_version"] != "4.1.126"
        or proof["stack"] != stack
    ):
        raise ValueError("重铺凭据与工程、板或编辑版本不匹配")
    fills = source_fills(doc)
    if (
        not fills
        or proof["rebuilt_sha256"] != digest(fills)
        or proof["saved_sha256"] != digest(fills)
    ):
        raise ValueError("覆铜与重铺、落盘复核摘要不同")
    if proof["reopened"] is not True or proof["drc"] is not True:
        raise ValueError("未完成重开及 DRC 复验")
    layers = proof["layers"]
    drills = proof["drills"]
    endpoints = proof["endpoints"]
    if type(endpoints) is not int or endpoints < 0:
        raise ValueError("端点数量非法")
    if type(drills["count"]) is not int or drills["count"] < 0:
        raise ValueError("钻孔数量非法")
    if set(layers) != {str(k) for k in stack}:
        raise ValueError("制造层凭据缺失")
    used = {r["layer"] for r in fills.values()}
    for k in stack:
        row = layers[str(k)]
        if (
            type(row["regions"]) is not int
            or row["regions"] <= 0
            or row["regions"] != row["cam_regions"]
            or row["unmatched"] != 0
        ):
            raise ValueError("制造层铜岛不匹配")
        if (
            type(row["plated_contacts"]) is not int
            or not 0 <= row["plated_contacts"] <= drills["count"]
            or type(row["endpoint_contacts"]) is not int
            or not row["plated_contacts"] <= row["endpoint_contacts"] <= endpoints
        ):
            raise ValueError("镀孔或端点接触计数非法")
        for obj in [row["metal"]] + ([row["pours"]] if k in used else []):
            if not 0 <= number(obj["xor_ratio"]) < 0.001:
                raise ValueError("制造层铜面差异超限")
    if sum(row["endpoint_contacts"] for row in layers.values()) < endpoints:
        raise ValueError("端点复验不完整")
    if not 0 <= number(drills["xor_ratio"]) < 0.001:
        raise ValueError("钻孔差异超限")
    units = proof["units"]
    if (
        not isinstance(units, dict)
        or set(units) != set(fills)
        or any(type(x) is not int or x not in (1, 10) for x in units.values())
    ):
        raise ValueError("未对全部覆铜确定单位")
    return units, {
        "method": METHOD,
        "sha256": sha256(raw).hexdigest(),
        "input_sha256": proof["input_sha256"],
        "layers": layers,
        "endpoints": endpoints,
        "drills": proof["drills"],
        "source": "explicit" if path is not None else "local",
    }
