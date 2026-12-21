"""副本重铺凭据。离线端只读本机验证缓存或调用者明确指定的可信文件。"""

import json
import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from .parser import loads, number

METHOD = "kelvinscope/rebuild-cam/2"
LEGACY_METHOD = "kelvinscope/rebuild-cam/1"
EDA_VERSION = "4.1.126.e878aa07"
PROOF_TTL = timedelta(days=90)


def digest(value):
    return sha256(
        json.dumps(
            value, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def proof_times(now=None):
    """Return UTC issue and expiry times for a newly verified proof."""
    now = now or datetime.now(UTC)
    issued = now.astimezone(UTC).replace(microsecond=0)
    expires = issued + PROOF_TTL
    return issued.isoformat().replace("+00:00", "Z"), expires.isoformat().replace(
        "+00:00", "Z"
    )


def require_fresh(proof, now=None):
    """Reject missing, malformed, future-dated, or expired credentials."""
    try:
        def parse_time(value):
            if value.endswith("Z"):
                value = value[:-1] + "+00:00"
            return datetime.fromisoformat(value)

        issued = parse_time(proof["created_at_utc"])
        expires = parse_time(proof["expires_at_utc"])
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("凭据缺少有效签发或失效时间") from exc
    if issued.utcoffset() is None or expires.utcoffset() is None:
        raise ValueError("凭据时间必须带 UTC 时区")
    now = now or datetime.now(UTC)
    if issued > now + timedelta(minutes=5):
        raise ValueError("凭据签发时间在未来")
    if expires <= now:
        raise ValueError("同版覆铜凭据已过期")
    if expires <= issued or expires - issued > PROOF_TTL:
        raise ValueError("凭据有效期超过 90 天")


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
    method = proof.get("method")
    if method == METHOD:
        require_fresh(proof)
        if proof.get("eda_version") != EDA_VERSION:
            raise ValueError("EDA 软件版本与覆铜制造层标定版本不匹配")
        if not isinstance(proof.get("project_uuid"), str) or not proof["project_uuid"]:
            raise ValueError("凭据未绑定编辑器工程身份")
    elif method == LEGACY_METHOD:
        if "created_at_utc" in proof or "expires_at_utc" in proof:
            require_fresh(proof)
    else:
        raise ValueError("不支持的覆铜凭据格式")
    if proof.get("client") != EDA_VERSION:
        raise ValueError("EDA 软件版本与覆铜制造层标定版本不匹配")
    if (
        proof["method"] not in {METHOD, LEGACY_METHOD}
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
    if (
        (method == METHOD and proof.get("saved") is not True)
        or proof["reopened"] is not True
        or proof["drc"] is not True
    ):
        raise ValueError("保存、重开或 DRC 复验未通过")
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
        "method": proof["method"],
        "sha256": sha256(raw).hexdigest(),
        "input_sha256": proof["input_sha256"],
        "layers": layers,
        "endpoints": endpoints,
        "drills": proof["drills"],
        "source": "explicit" if path is not None else "local",
    }
