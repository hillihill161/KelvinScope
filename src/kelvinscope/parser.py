"""工程清单与追加式文档日志。记录定位不依赖文件名或图元类型。"""

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path


def number(n):
    if isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n):
        raise ValueError(f"非法数值 {n!r}")
    return n


def finite(s):
    return number(float(s))


def loads(data):
    return json.loads(data, parse_float=finite, parse_constant=finite)


def string(x):
    if not isinstance(x, str):
        raise TypeError(f"需要字符串，收到 {x!r}")
    return x


def key(s):
    if isinstance(s, list):
        return json.dumps(s, ensure_ascii=False, separators=(",", ":"))
    if isinstance(s, str) and s.startswith("["):
        return key(loads(s))
    if not isinstance(s, (str, int)) or s == "":
        raise ValueError("图元 ID 缺失")
    return str(s)


@dataclass
class Record:
    type: str
    id: str
    data: dict | None
    src: dict

    @property
    def rank(self):
        return self.src["ticket"], self.src["client"]

    def parts(self, count):
        a = loads(self.id)
        if not isinstance(a, list) or len(a) != count or a[0] != self.type:
            raise ValueError("复合 ID 不匹配")
        return a[1:]


@dataclass
class Document:
    head: dict
    src: dict
    rows: dict = field(default_factory=dict)
    changes: list = field(default_factory=list)
    pad_copies: dict = field(default_factory=dict)
    editor: dict | None = None
    legacy_evidence: dict | None = None

    def pad_variants(self, rid):
        copies = self.pad_copies.get(rid, [])
        if any(r.data != copies[0].data for r in copies[1:]):
            return copies
        return []

    @property
    def id(self):
        return self.head["uuid"]

    @property
    def type(self):
        return self.head["docType"]

    @property
    def deleted(self):
        r = self.rows.get("DELETE_DOC")
        return bool(r and r.data and r.data.get("isDelete"))

    def active(self, *types):
        return [
            r
            for r in self.rows.values()
            if r.data is not None
            and r.type != "DELETE_DOC"
            and (not types or r.type in types)
        ]

    def one(self, t):
        return next((r.data for r in self.active(t)), {})

    def describe(self):
        return {
            "uuid": self.id,
            "type": self.type,
            "source": self.src,
            "edit_version": self.head.get("editVersion"),
            "version": self.head.get("version"),
            "deleted": self.deleted,
            "meta": self.one("META"),
            "records": Counter(r.type for r in self.active()),
            "changes": self.changes,
        }


def issue(log, code, message, source=None, level="error", **context):
    log.append(
        dict(
            code=code, message=str(message), source=source or {}, level=level, **context
        )
    )


def read_stream(data, file, docs, log):
    doc = None
    decoder = json.JSONDecoder()
    for line_no, raw in enumerate(data.splitlines(), 1):
        src = {"file": file, "line": line_no}
        try:
            if doc:
                src["doc"] = doc.id
            line = raw.decode("utf-8-sig").strip()
            if not line:
                continue
            h, i = decoder.raw_decode(line)
            t = string(h["type"])
            if t == "DOCHEAD":
                doc = None
                src.pop("doc", None)
            if line[i : i + 2] != "||":
                raise ValueError("缺少 ||")
            body = line[i + 2 :].removesuffix("|").strip()
            v = loads(body) if body else None
            if body and not isinstance(v, dict):
                raise ValueError("载荷应为对象或空串")
            if t == "DOCHEAD":
                uid = string(v["uuid"])
                domain = string(v["docType"])
                if not uid or not domain:
                    raise ValueError("空文档头")
                if domain not in {
                    "PCB",
                    "SCH",
                    "SCH_PAGE",
                    "SYMBOL",
                    "DEVICE",
                    "FOOTPRINT",
                    "BLOB",
                    "PANEL",
                    "PANEL_LIB",
                    "CONFIG",
                    "BOARD",
                    "FONT",
                    "INSTANCE",
                    "VARIANT",
                    "COMPONENT_GROUP",
                    "COMPONENT_GROUP_DATA",
                    "SIMULATION",
                    "SIMULATION_SCH",
                }:
                    issue(
                        log,
                        "UNKNOWN_DOC",
                        f"未知文档类型 {domain}",
                        dict(src, doc=uid),
                        "warning",
                    )
                client = string(v.get("client", ""))
                src.update(doc=uid, client=client)
                doc = docs.setdefault((domain, uid), Document(v, src))
                if number(v.get("updateTime", 0)) > number(
                    doc.head.get("updateTime", 0)
                ):
                    doc.head, doc.src = v, src
                continue
            if t == "EDIT_HEAD":
                continue
            if not doc:
                raise ValueError("图元缺少有效文档头")
            rid = "DELETE_DOC" if t == "DELETE_DOC" else key(h.get("id"))
            ticket = h.get("ticket", 0)
            if type(ticket) != int:
                raise ValueError("ticket 应为整数")
            src.update(id=rid, ticket=ticket, client=client, type=t)
            if t == "DELETE_DOC" and (not v or type(v.get("isDelete")) != bool):
                raise ValueError("非法文档删除标志")
            if t == "META" and v is None:
                raise ValueError("META 不可空载荷")
            if "ticket" not in h:
                issue(log, "NO_TICKET", "缺少逻辑时钟，按 0 处理", src, "warning")
            if h.get("pend") or h.get("revoke"):
                raise ValueError("不支持协同未决记录")
            row = Record(t, rid, v, src)
            prev = doc.rows.get(rid)
            if prev and prev.rank == row.rank:
                if (
                    doc.type == "FOOTPRINT"
                    and prev.type == t == "PAD"
                    and prev.data
                    and v
                ):
                    # 内嵌封装可能在原理图与不同 PCB 中携带不同的内层铜环设置。
                    # 先收到的两条即使相同也要保留各自来源，后面可能还有第三种定义。
                    doc.pad_copies.setdefault(rid, [prev]).append(row)
                elif prev.data != v or prev.type != t:
                    issue(
                        log,
                        "CONFLICT",
                        "相同时钟和客户端出现不同载荷，保留首条供排查",
                        src,
                        previous=prev.src,
                    )
            if prev or v is None or t == "DELETE_DOC":
                doc.changes.append(
                    {
                        "source": src,
                        "previous": prev.src if prev else None,
                        "empty": v is None,
                        "selected": not prev or row.rank > prev.rank,
                    }
                )
            if not prev or row.rank > prev.rank:
                doc.pad_copies.pop(rid, None)
                doc.rows[rid] = row
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OverflowError,
            RecursionError,
        ) as e:
            issue(log, "BAD_RECORD", e, src)
            if b"DOCHEAD" in raw:
                doc = None


def project_entry(path):
    entry = Path(path).resolve(strict=True)
    if entry.is_dir():
        found = [
            p
            for p in entry.iterdir()
            if p.suffix.lower() in (".eprj3", ".eprj2") and p.is_file()
        ]
        if len(found) != 1:
            raise ValueError(
                f"{entry} 有 {len(found)} 个入口，请指定唯一 .eprj3 或 .eprj2 文件"
            )
        entry = found[0].resolve(strict=True)
    if not entry.is_file() or entry.suffix.lower() not in (".eprj3", ".eprj2"):
        raise ValueError("仅支持 .eprj3 文件夹工程或 .eprj2 单文件工程")
    return entry


def check_output(entry, output):
    # 单文件工程的父目录可能就是整个工作区。
    root = entry if entry.suffix.lower() == ".eprj2" else entry.parent
    if Path(output).resolve().is_relative_to(root):
        raise ValueError("输出目录必须位于输入工程之外")


def read_project(path):
    entry = project_entry(path)
    if entry.suffix.lower() == ".eprj2":
        from .legacy import read_legacy

        info, docs, hashes, log = read_legacy(entry)
        return assemble_project(entry, info, info["profile"], docs, hashes, log)
    root = entry.parent
    manifest = entry.read_bytes()
    try:
        info = loads(manifest.decode("utf-8-sig"))
        if info.get("format", "folder") != "folder" or not isinstance(
            info["profile"], dict
        ):
            raise ValueError("缺少 folder 工程清单")
        profile = {
            k: info["profile"].get(k, {})
            for k in ("boards", "schematics", "sheets", "pcbs", "panels")
        }
        for group in profile.values():
            if not isinstance(group, dict) or not all(
                isinstance(v, dict) for v in group.values()
            ):
                raise ValueError("profile 项异常")
    except (ValueError, TypeError, AttributeError, KeyError) as e:
        raise ValueError(f"{entry}: {e}") from e
    docs = {}
    log = []
    hashes = {entry.name: sha256(manifest).hexdigest()}
    for folder in ("pcb", "sch", "library", "lib"):
        for p in sorted((root / folder).rglob("*")):
            if not p.is_file() or p.suffix.lower() not in (
                ".epcb2",
                ".esch2",
                ".ecfg",
                ".esym2",
                ".efoo2",
                ".edev2",
            ):
                continue
            name = p.relative_to(root).as_posix()
            if not p.resolve().is_relative_to(root):
                raise ValueError(f"工程外引用 {name}")
            try:
                data = p.read_bytes()
            except OSError as e:
                issue(log, "READ_ERROR", e, {"file": name})
                continue
            hashes[name] = sha256(data).hexdigest()
            read_stream(data, name, docs, log)
    return assemble_project(entry, info, profile, docs, hashes, log)


def assemble_project(entry, info, profile, docs, hashes, log):
    live = {k: d for k, d in docs.items() if not d.deleted}
    for doc in live.values():
        for rid in doc.pad_copies:
            variants = doc.pad_variants(rid)
            if not variants:
                continue
            issue(
                log,
                "PAD_VARIANTS",
                "封装焊盘有多份定义，按 PCB 实例核对",
                variants[0].src,
                "info",
                variants=[{"source": r.src, "raw": r.data} for r in variants],
            )
    for kind, group, ref, target in [
        ("PCB", "pcbs", "board", "boards"),
        ("SCH", "schematics", "board", "boards"),
        ("SCH_PAGE", "sheets", "schematic_uuid", "schematics"),
    ]:
        for uid, item in profile[group].items():
            src = {"file": entry.name, "doc": uid}
            if (kind, uid) not in live:
                issue(log, "MISSING_DOC", f"{kind} 清单引用缺失或已删除", src)
            if item.get(ref) and str(item[ref]) not in profile[target]:
                issue(log, "MISSING_REF", f"{ref} 引用不存在", src)
        for (t, uid), d in live.items():
            if t == kind and uid not in profile[group]:
                issue(
                    log, "UNLISTED", f"{kind} 未列入工程清单，仍读取", d.src, "warning"
                )
    if info.get("pcb_count", len(profile["pcbs"])) != len(profile["pcbs"]):
        issue(
            log,
            "PCB_COUNT",
            "顶层 pcb_count 与 profile.pcbs 不一致，采用清单与文档 UUID",
            {"file": entry.name},
            "info",
        )
    project = {
        "entry": entry.name,
        "name": info.get("name", entry.stem),
        "format": info.get("format", "folder"),
        "metadata": {
            k: info[k]
            for k in (
                "created_at",
                "updated_at",
                "version",
                "pcb_count",
                "uuid",
                "formatVersion",
            )
            if k in info
        },
        "profile": profile,
        "files": hashes,
        "documents": [d.describe() for d in docs.values()],
        "diagnostics": log,
    }
    if entry.suffix.lower() == ".eprj2":
        project["conversion"] = info["conversion"]
    return project, live
