"""同一组记录生成三个离线视图。"""

import csv
import html
import io
import itertools
import math
from bisect import bisect_left
from collections import Counter
from pathlib import Path
from statistics import median

from .. import __version__
from . import STAGES, STATES, save


def metrics(rows):
    boards = [b for r in rows for b in r["pcbs"]]
    unseen = sum(
        len(set(r["expected_pcbs"]) - {b["uuid"] for b in r["pcbs"]}) for r in rows
    )
    values = {}

    def metric(name, num, den, scope, unknown, value=None, unit="%"):
        if value is None and den:
            value = num / den * 100
        values[name] = {
            "numerator": num,
            "denominator": den,
            "scope": scope,
            "unverified": unknown,
            "value": round(value, 4) if value is not None else None,
            "unit": unit,
        }

    def rate(name, source, fn, scope, extra=0):
        obs = [fn(b) for b in source]
        metric(
            name,
            obs.count(True),
            len(obs) - obs.count(None),
            scope,
            obs.count(None) + extra,
        )

    rate(
        "工程读取",
        rows,
        lambda r: None if r["A"] == "NOT_RUN" else r["A"] in ("PASS", "WARN"),
        "A 无错误的工程 / 已尝试",
    )
    for title, key in [("几何重建", "B"), ("物理连通检查", "C")]:
        rate(
            title,
            boards,
            lambda b, key=key: (
                None
                if b["stages"][key] == "NOT_RUN"
                else key in b["seconds"] and b["stages"][key] != "ERROR"
            ),
            "执行至返回的 PCB，含阻断及不支持",
            unseen,
        )
        rate(
            title + "无阻断",
            boards,
            lambda b, key=key: (
                None
                if b["stages"][key] == "NOT_RUN"
                else b["stages"][key] in ("PASS", "WARN")
            ),
            "PASS 或 WARN / 已尝试 PCB",
            unseen,
        )
    geo = [b["geometry"] for b in boards if "geometry" in b]
    metric(
        "有效覆铜",
        sum(g["accepted"] for g in geo),
        sum(g["pours"] for g in geo),
        "采信区 / 有效父记录，未核验按缺几何 PCB 计",
        len(boards) - len(geo) + unseen,
    )
    rate(
        "分流候选",
        boards,
        lambda b: bool(b["automatic"]["shunts"]) if "automatic" in b else None,
        "有候选 / 已筛查 PCB",
        unseen,
    )
    rate(
        "采样通道",
        boards,
        lambda b: (
            bool(b["automatic"]["channels"])
            if b.get("automatic", {}).get("dual_netlist")
            else None
        ),
        "分层拓扑识别返回通道 / 匹配双网表的 PCB",
        unseen,
    )
    rate(
        "离线拓扑线索",
        boards,
        lambda b: (
            bool(b["automatic"]["channels"])
            if b.get("automatic", {}).get("verification_level") == "project_only"
            else None
        ),
        "无外部双网表时离线符号+PCB 返回通道线索 / project_only PCB",
        unseen,
    )
    rate(
        "非电阻传感提示",
        boards,
        lambda b: (
            bool(b["automatic"].get("non_shunt_sensors"))
            if "automatic" in b
            else None
        ),
        "检出非电阻分流电流传感器件 / 已筛查 PCB",
        unseen,
    )
    rate(
        "阻值料号冲突",
        boards,
        lambda b: (
            bool(b["automatic"].get("value_conflicts"))
            if "automatic" in b
            else None
        ),
        "触发 VALUE_PART_CONFLICT / 已筛查 PCB",
        unseen,
    )
    for title, key in [
        ("分流", "shunt_review"),
        ("通道", "channel_review"),
        ("离线通道", "channel_review_project_only"),
    ]:
        checked = [b[key] for b in boards if key in b]
        correct = sum(len(v["correct"]) for v in checked)
        for field, desc, den in [
            ("false_positive", "误报", "全部预测"),
            ("missed", "漏报", "已确认目标"),
        ]:
            n = sum(len(v[field]) for v in checked)
            metric(
                title + desc,
                n,
                n + correct,
                f"独立完整标注中按身份计 / {den}，未核验按 PCB 计",
                len(boards) - len(checked) + unseen,
            )
    applicable = [b for b in boards if b["stages"]["E"] != "NOT_APPLICABLE"]
    for mode, label in [("confirmed", "定量可执行"), ("assumption", "假设工况执行")]:
        rate(
            label,
            applicable,
            lambda b, mode=mode: (
                None
                if b["stages"]["E"] == "NOT_RUN"
                else b.get("numeric", {}).get("mode") == mode
            ),
            "有求解结果 / 已尝试 E 的适用 PCB",
            unseen,
        )
    rate(
        "网格收敛",
        applicable,
        lambda b: (
            b["numeric"]["status"] in ("verified", "stable") if "numeric" in b else None
        ),
        "稳定或解析验证 / 返回数值的 PCB，含假设",
        unseen,
    )
    for state, name in [("ERROR", "程序异常"), ("TIMEOUT", "超时")]:
        rate(
            name,
            rows,
            lambda r, state=state: (
                None if r["status"] == "NOT_RUN" else r["status"] == state
            ),
            "已尝试工程",
        )
    rate(
        "内存告警",
        rows,
        lambda r: (
            None
            if r["status"] == "NOT_RUN"
            else bool(r.get("memory_pressure"))
            or any(d["code"] == "MEMORY_PRESSURE" for d in r["diagnostics"])
        ),
        "触发 MEMORY_PRESSURE 告警 / 已尝试工程",
    )
    rate(
        "自动降并发",
        rows,
        lambda r: (
            None
            if r["status"] == "NOT_RUN"
            else bool(r.get("scheduling", {}).get("downgraded"))
        ),
        "多并发下触发大板自动降为单并发 / 已尝试工程",
    )
    for name, key, unit, scale, agg in [
        ("平均耗时", "seconds", "s", 1, lambda a: sum(a) / len(a)),
        ("中位耗时", "seconds", "s", 1, median),
        (
            "P95 耗时",
            "seconds",
            "s",
            1,
            lambda a: sorted(a)[math.ceil(0.95 * len(a)) - 1],
        ),
        ("进程峰值", "peak_bytes", "MiB", 2**20, max),
        ("临时文件", "temp_bytes", "MiB", 2**20, max),
    ]:
        obs = [r[key] / scale for r in rows if r.get(key) is not None]
        metric(
            name,
            sum(obs) if name == "平均耗时" else len(obs),
            len(obs) if name == "平均耗时" else len(rows),
            "总秒 / 有计时工程"
            if name == "平均耗时"
            else "观测数 / 工程数，含超时。临时文件为退出时专属临时目录",
            len(rows) - len(obs),
            agg(obs) if obs else None,
            unit,
        )
    return values


def esc(value):
    return html.escape(str(value), quote=True)


def flat(rows):
    for r in rows:
        for b in r["pcbs"] or [{}]:
            g = b.get("geometry", {})
            auto = b.get("automatic", {})
            codes = sorted(
                {d["code"] for d in r["diagnostics"] + b.get("diagnostics", [])}
            )
            ch_list = auto.get("channels") or []
            topos = sorted({c.get("topology", "") for c in ch_list if c.get("topology")})
            out_types = sorted(
                {c.get("output_type", "") for c in ch_list if c.get("output_type")}
            )
            yield dict(
                sample_id=r["sample_id"],
                category=r["category"],
                name=r["name"],
                pcb=b.get("uuid", ""),
                title=b.get("name", ""),
                layers=len(g["stack"]) if g else None,
                status=r["status"],
                **{
                    k: b.get("stages", {}).get(k, r["A"] if k == "A" else "NOT_RUN")
                    for k in STAGES
                },
                accepted=g.get("accepted"),
                pours=g.get("pours"),
                shunts=len(auto["shunts"]) if auto else None,
                channels=len(ch_list) if auto.get("verification_level") else None,
                verification_level=auto.get("verification_level") or "",
                topologies=" ".join(topos),
                output_types=" ".join(out_types),
                non_shunt_sensors=len(auto.get("non_shunt_sensors", []))
                if auto
                else None,
                value_conflicts=len(auto.get("value_conflicts", [])) if auto else None,
                excluded_loops=len(auto.get("excluded_loops", [])) if auto else None,
                seconds=r["seconds"],
                peak_bytes=r["peak_bytes"],
                temp_bytes=r["temp_bytes"],
                codes=" ".join(codes),
                input_sha256=r["input_sha256"],
                detail=r.get("detail", ""),
                version=r["version"],
            )


def tablehead():
    return [
        "sample_id",
        "category",
        "name",
        "pcb",
        "title",
        "layers",
        "status",
        *STAGES,
        "accepted",
        "pours",
        "shunts",
        "channels",
        "verification_level",
        "topologies",
        "output_types",
        "non_shunt_sensors",
        "value_conflicts",
        "excluded_loops",
        "seconds",
        "peak_bytes",
        "temp_bytes",
        "codes",
        "input_sha256",
        "detail",
        "version",
    ]


def bars(title, counts):
    scale = max(counts.values(), default=1) or 1
    return (
        "<section><h3>"
        + esc(title)
        + "</h3>"
        + "".join(
            f'<div class="bar"><span>{esc(k)}</span><i style="width:{v / scale * 100:.2f}%"></i><strong>{v}</strong></div>'
            for k, v in counts.items()
        )
        + "</section>"
    )


def options(title, items):
    return (
        '<select aria-label="'
        + title
        + '"><option value="">'
        + title
        + "</option>"
        + "".join("<option>" + esc(x) + "</option>" for x in sorted(set(items)))
        + "</select>"
    )


def render(rows, m, base, table, cancelled):
    prev = {r["sample_id"]: r for r in (base or {}).get("samples", [])}
    boards = [b for r in rows for b in r["pcbs"]]
    errors = Counter()
    for r in rows:
        for code in {
            d["code"]
            for ds in [r["diagnostics"], *[b["diagnostics"] for b in r["pcbs"]]]
            for d in ds
            if d["level"] != "info"
        }:
            errors[code] += 1

    def bins(key, factor, edges):
        labels = [
            f"≤ {edges[0]}",
            *[f"({lo}, {hi}]" for lo, hi in itertools.pairwise(edges)],
            f"> {edges[-1]}",
        ]
        data = dict.fromkeys(labels, 0)
        for r in rows:
            if r.get(key) is not None:
                n = r[key] / factor
                data[labels[bisect_left(edges, n)]] += 1
        return data

    out = [
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>KelvinScope · 工程核验</title><style>
*{box-sizing:border-box}body{background:#f2f5f6;margin:0 auto;padding:30px 4%;max-width:1620px;color:#102937;font:14px/1.6 'Microsoft YaHei',sans-serif}
header{background:#102e3b;color:#f7fbfa;padding:26px 32px;border-left:6px solid #29b6a7;border-radius:8px}header a{color:#95ece1}a{color:#02665f}h1,h2,h3,p{margin:6px 0}h1{font-size:28px}h2{margin-top:24px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;margin:16px 0}section,.scroll{background:white;border:1px solid #d8e3e6;border-radius:8px;padding:15px;overflow:auto}
.bar{display:grid;grid-template-columns:minmax(115px,1.5fr) 1fr 34px;align-items:center;gap:7px;font:13px/1.9 monospace}.bar span{overflow-wrap:anywhere}.bar i{background:#179a91;height:8px;border-radius:3px}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}td,th{text-align:left;padding:9px;border-bottom:1px solid #e4eaed;white-space:nowrap}th{color:#436170;background:#f4f8f8}td.wrap{white-space:normal;min-width:180px}select,input{margin:8px 8px 10px 0;padding:8px;border:1px solid #aec3cb;border-radius:4px}
.PASS{color:#007364}.WARN,.BLOCKED,.NEEDS_REVIEW,.UNSUPPORTED{color:#a0510b}.TIMEOUT,.ERROR{color:#ba2323;font-weight:bold}.NOT_RUN,.NOT_APPLICABLE{color:#627786}summary{cursor:pointer}details{max-width:440px;white-space:normal;overflow-wrap:anywhere}small{color:#54717c}tr:hover{background:#f5fbfb}
</style><header>KelvinScope　"""
        + __version__
        + """　/　development<h1>真实工程批量核验</h1>""",
        f'{len(rows)} 个工程　·　{len(boards)} 张已读取 PCB　·　{"已取消" if cancelled else "运行结束"}　·　<a href="样本测试结果.json">JSON</a>　<a href="样本测试结果.csv">CSV</a></header>',
        '<p>阶段 A 工程读取按工程计，B 几何、C 连通、D 采样、E 定量按 PCB 计。完成检查可以返回阻断。候选和网格稳定均不证明实板精度。</p><div class="grid">',
        bars("工程类别", Counter(r["category"] for r in rows)),
        bars(
            "铜层数 · PCB",
            Counter(str(x["layers"]) + " 层" for x in table if x["layers"]),
        ),
        bars("诊断影响工程数 · 前八", dict(errors.most_common(8))),
        bars("耗时分档 · 秒", bins("seconds", 1, [2, 5, 15, 60, 180])),
        bars("进程峰值分档 · MiB", bins("peak_bytes", 2**20, [100, 200, 500, 1000])),
        bars(
            "采样通道拓扑类型",
            Counter(
                ch.get("topology", "unknown")
                for b in boards
                for ch in (b.get("automatic", {}).get("channels") or [])
            )
            or {"无": 0},
        ),
    ]
    for key, title in zip(
        STAGES, ["工程读取", "几何重建", "物理连通", "采样识别", "定量分析"]
    ):
        out.append(
            bars(
                key + " · " + title,
                Counter(
                    [r["A"] for r in rows]
                    if key == "A"
                    else [b["stages"][key] for b in boards]
                ),
            )
        )
    out.extend(
        [
            "</div><h2>工程与 PCB</h2>",
            options("全部类别", [x["category"] for x in table]),
            options("全部状态", STATES),
            options("全部诊断", [c for x in table for c in x["codes"].split()]),
            '<input placeholder="编号、名称或 UUID"><b id="count"></b><div class="scroll"><table><thead><tr>',
        ]
    )
    out.extend(
        "<th>" + s + "</th>"
        for s in [
            "工程 / 详情",
            "PCB / 铜层",
            "A",
            "B",
            "C",
            "D",
            "E",
            "覆铜",
            "分流 / 通道",
            "秒",
            "峰值 MiB",
            "诊断与依据",
        ]
    )
    out.append('</tr></thead><tbody id="records">')
    for x, (r, b) in zip(
        table, ((row, board) for row in rows for board in row["pcbs"] or [{}])
    ):
        states = " ".join(x[k] for k in STAGES)
        out.append(
            f'<tr data-cat="{esc(x["category"])}" data-st="{states} {x["status"]}" data-codes="{esc(x["codes"])}"><td>'
        )
        sid = esc(x["sample_id"])
        out.append(
            (f'<a href="{esc(x["detail"])}">{sid}</a>' if x["detail"] else sid)
            + "<br>"
            + esc(x["name"])
            + "</td>"
        )
        out.append(
            f"<td>{esc(x['title'])} · {x['layers'] or '—'}<br><small>{esc(x['pcb'])}</small></td>"
        )
        out.extend(f'<td class="{x[k]}">{x[k]}</td>' for k in STAGES)

        def show(k, x=x):
            return x[k] if x[k] is not None else "—"

        memory = round(x["peak_bytes"] / 2**20, 1) if x["peak_bytes"] else "—"
        out.append(
            f"<td>{show('accepted')}/{show('pours')}</td><td>{show('shunts')} / {show('channels')}</td><td>{show('seconds')}</td><td>{memory}</td>"
        )
        msgs = {}
        for d in r["diagnostics"] + b.get("diagnostics", []):
            if d["code"] not in msgs:
                msgs[d["code"]] = d["message"][:190]
        out.append(
            "<td><details><summary>诊断 "
            + str(len(msgs))
            + " 类</summary>"
            + esc("、".join(b.get("missing", [])))
        )
        for key, val in msgs.items():
            out.append(f"<p><b>{esc(key)}</b> {esc(val)}</p>")
        auto_b = b.get("automatic") or {}
        if auto_b.get("channels"):
            vtag = (
                "双网表"
                if auto_b.get("verification_level") == "dual_netlist"
                else "离线线索"
            )
            ch_parts = [
                f"{c['shunt']}→{c['amp']} [{c.get('topology')}/{c.get('output_type')}]"
                for c in auto_b["channels"]
            ]
            out.append(
                f"<p><small>拓扑（{vtag}）· {esc(' ; '.join(ch_parts))}</small></p>"
            )
        if auto_b.get("excluded_loops"):
            lp_parts = [
                f"{x['shunt']}→{x['ic']} ({x.get('topology')})"
                for x in auto_b["excluded_loops"]
            ]
            out.append(
                f"<p><small>已排除控制回路 · {esc(' ; '.join(lp_parts))}</small></p>"
            )
        if auto_b.get("non_shunt_sensors"):
            ns_parts = [
                f"{x['ref']}({x.get('part') or ''}:{x.get('kind')})"
                for x in auto_b["non_shunt_sensors"]
            ]
            out.append(
                f"<p><small>非电阻分流传感 · {esc(' ; '.join(ns_parts))}</small></p>"
            )
        if auto_b.get("value_conflicts"):
            vc_parts = [
                f"{x['ref']}:{x['value_raw']}≠{x['part_raw']}({x['part_token']})"
                for x in auto_b["value_conflicts"]
            ]
            out.append(
                f"<p><small>阻值冲突 · {esc(' ; '.join(vc_parts))}</small></p>"
            )
        if b.get("c_phases"):
            parts = [
                f"{k}:{v['seconds']}s"
                for k, v in b["c_phases"].items()
                if isinstance(v, dict) and "seconds" in v
            ]
            if parts:
                out.append(f"<p><small>C 子阶段 · {esc(' / '.join(parts))}</small></p>")
        for key in ("layers_file", "file", "optimization"):
            name = b.get(key) or b.get("numeric", {}).get(key)
            if name:
                href = Path(x["detail"]).parent / name
                out.append(f'<a href="{esc(href.as_posix())}">{esc(name)}</a> ')
        out.append("</details></td></tr>")
    out.append("""</tbody></table></div><script>
const [cat,state,code,query]=document.querySelectorAll("select,input");
function filter(){let n=0;for(const tr of document.querySelectorAll("#records tr")){
tr.hidden=!!((cat.value&&tr.dataset.cat!==cat.value)||(state.value&&!tr.dataset.st.split(" ").includes(state.value))||(code.value&&!tr.dataset.codes.split(" ").includes(code.value))||!tr.textContent.toLowerCase().includes(query.value.toLowerCase()));if(!tr.hidden)n++}
document.querySelector("#count").textContent=n+" 行"}
for(const el of [cat,state,code,query])el.oninput=filter;filter()</script>
<h2>指标与计数口径</h2><div class="scroll"><table><tr><th>指标</th><th>结果</th><th>分子 / 分母</th><th>未核验</th><th>范围</th></tr>""")
    for name, v in m.items():
        value = str(v["value"]) + v["unit"] if v["value"] is not None else "—"
        out.append(
            f'<tr><td>{name}</td><td>{value}</td><td>{v["numerator"]} / {v["denominator"]}</td><td>{v["unverified"]}</td><td class="wrap">{v["scope"]}</td></tr>'
        )
    out.append("</table></div>")
    if prev:
        out.append(
            '<h2>相同输入的前后对照</h2><p>仅匹配输入摘要相同的工程。不同执行阶段、并行度和限时时间不能直接比较加速比。</p><div class="scroll"><table><tr><th>编号</th><th>原状态</th><th>现状态</th><th>原秒数</th><th>现秒数</th><th>原候选数</th><th>现候选数</th></tr>'
        )
        for r in rows:
            old = prev.get(r["sample_id"])
            if (
                old
                and old.get("input_sha256") == r.get("input_sha256")
                and r.get("input_sha256")
            ):

                def candidates(row):
                    return (
                        sum(len(b["automatic"]["shunts"]) for b in row["pcbs"])
                        if row["pcbs"] and all("automatic" in b for b in row["pcbs"])
                        else "—"
                    )

                out.append(
                    "<tr>"
                    + "".join(
                        f"<td>{esc(v)}</td>"
                        for v in [
                            r["sample_id"],
                            old["status"],
                            r["status"],
                            old["seconds"],
                            r["seconds"],
                            candidates(old),
                            candidates(r),
                        ]
                    )
                    + "</tr>"
                )
        out.append("</table></div>")
    return "".join(out) + "</html>"


def report(out, rows, base, cancelled):
    values = metrics(rows)
    table = list(flat(rows))
    save(
        out / "样本测试结果.json",
        {
            "schema": "kelvinscope.batch.1",
            "version": __version__,
            "cancelled": cancelled,
            "metrics": values,
            "samples": rows,
            "baseline": base,
        },
    )
    buf = io.StringIO()
    csvout = csv.DictWriter(buf, fieldnames=tablehead())
    csvout.writeheader()
    for x in table:
        csvout.writerow(
            {
                k: "'" + v
                if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                else v
                for k, v in x.items()
            }
        )
    save(out / "样本测试结果.csv", "\ufeff" + buf.getvalue())
    save(
        out / "真实工程批量测试报告.html", render(rows, values, base, table, cancelled)
    )
