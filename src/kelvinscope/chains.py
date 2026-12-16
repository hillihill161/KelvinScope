"""由同一输入的 JLCEDA 双网表和物理连通区识别直接连接的半桥采样链。"""

from .detection import ohms
from .proof import digest


def unique(values, what):
    values = list(values)
    if len(values) != 1:
        raise ValueError(f"{what} 需要唯一结果，实际 {len(values)}，请核对端口")
    return values[0]


def identify(data, nets):
    b = unique(data["pcbs"], "PCB")
    files = data["project"]["files"]
    if (
        b["uuid"] != nets["uuid"]
        or not files
        or any(nets["files"].get(k) != v for k, v in files.items())
    ):
        raise ValueError("网表与输入摘要或 PCB 身份不符")

    def index(side):
        rows = list(nets[side]["components"].values())
        by_ref = {x["props"]["Designator"]: x for x in rows}
        if len(rows) != len(by_ref):
            raise ValueError("重复位号，请人工消歧")
        return by_ref

    sch, pcb = index("schematic"), index("pcb")
    components = {c["ref"]: c for c in b["components"]}

    def pins(ref):
        return sch[ref]["pinInfoMap"].values()

    def get(ref, num, uid=None):
        p = unique(
            (
                p
                for p in b["pads"]
                if p["ref"] == ref
                and p["num"] == num
                and (uid is None or uid == p["id"])
            ),
            ref + "." + num,
        )
        for table in (sch, pcb):
            pin = unique(
                (x for x in table[ref]["pinInfoMap"].values() if x["number"] == num),
                ref + "." + num,
            )
            if pin["net"] != p["net"] or not p["net"]:
                raise ValueError(f"{ref}.{num} 网表与铜面不符")
        region = unique(
            {b["islands"][k]["region"] for k in p["islands"]},
            ref + "." + num + " 导电区",
        )
        return {
            "ref": ref,
            "pad": num,
            "id": p["id"],
            "net": p["net"],
            "layer": p["layers"][0],
            "region": region,
            "xy_mm": p["center_mm"],
            "source": p.get("mapping") or p["source"],
            "sheet": components[ref]["sheet"],
            "pin": next(x["name"] for x in pins(ref) if x["number"] == num),
        }

    result = []
    for ref in sch:
        byname = {p["name"]: p for p in pins(ref)}
        if not {"IN+", "IN-", "OUT"} <= byname.keys():
            continue
        pair = {byname[k]["net"] for k in ("IN+", "IN-")}
        matched = [
            x
            for x in b["shunts"]
            if len(x["pins"]) == 2 and {p["net"] for p in x["pins"]} == pair
        ]
        if not matched:
            continue
        resistance = unique(matched, ref + " 分流器")
        rs = resistance["ref"]
        ohm = resistance["resistance_ohm"]
        if not ohm or any(ohms(t[rs]["props"].get("Value")) != ohm for t in [sch, pcb]):
            raise ValueError(rs + " 阻值不一致")
        for device in (rs, ref):
            if any(
                t[device]["props"].get("Manufacturer Part")
                != components[device]["part"]
                for t in (sch, pcb)
            ):
                raise ValueError(device + " 型号不一致")
        pos, neg, out = [get(ref, byname[k]["number"]) for k in ("IN+", "IN-", "OUT")]
        adc = unique(
            (
                get(p["ref"], p["num"])
                for p in b["pads"]
                if p["net"] == out["net"] and p["ref"] != ref
            ),
            ref + " 接收端",
        )
        fets = [r for r in sch if {"S", "G", "D"} <= {p["name"] for p in pins(r)}]

        def terminals(r, p):
            pads = [q for q in b["pads"] if q["ref"] == r and q["num"] == p["number"]]
            if not pads:
                raise ValueError(r + " 缺少实体焊盘")
            return [get(r, p["number"], q["id"]) for q in pads]

        def group(pin, fets=fets, pair=pair):
            return [
                q
                for r in fets
                for p in pins(r)
                if p["name"] == pin and p["net"] in pair
                for q in terminals(r, p)
            ]

        high, low = group("S"), group("D")
        phase = unique(
            {p["net"] for p in high} & {p["net"] for p in low}, ref + " 桥臂"
        )
        motor = unique(pair - {phase}, ref + " 负载网")

        def end(net, resistance=resistance, rs=rs):
            p = unique((p for p in resistance["pins"] if p["net"] == net), rs)
            return get(rs, p["num"])

        a, z = end(phase), end(motor)
        wire = unique(
            (
                get(p["ref"], p["num"])
                for p in b["pads"]
                if p["net"] == motor and p["plated"]
            ),
            rs + " 负载接线孔",
        )
        polarity = 1 if pos["region"] == a["region"] else -1
        if (
            any(p["region"] != a["region"] for p in high + low)
            or wire["region"] != z["region"]
            or {pos["region"], neg["region"]} != {a["region"], z["region"]}
            or out["region"] != adc["region"]
        ):
            raise ValueError(ref + " 端点物理断开")

        def rail(group, pin, ref=ref):
            return unique(
                {
                    t["net"]
                    for r in {q["ref"] for q in group}
                    for p in pins(r)
                    if p["name"] == pin
                    for t in terminals(r, p)
                },
                ref + " 桥臂电源端",
            )

        result.append(
            {
                "name": out["net"],
                "shunt": rs,
                "part": components[rs]["part"],
                "ohm": ohm,
                "amp": ref,
                "amp_part": components[ref]["part"],
                "shunt_in": a,
                "shunt_out": z,
                "sense_plus": pos,
                "sense_minus": neg,
                "output": out,
                "adc": adc,
                "sink": wire,
                "high": high,
                "low": low,
                "high_rail": rail(high, "D"),
                "low_rail": rail(low, "S"),
                "polarity": polarity,
            }
        )
    if not result:
        raise ValueError("未找到直连差分通道，需人工指定")
    return {
        "pcb": b["uuid"],
        "input_sha256": digest(files),
        "counts": b["counts"],
        "stack": b["stack"],
        "errors": [d for d in b["diagnostics"] if d["level"] == "error"],
        "channels": sorted(result, key=lambda c: c["name"]),
    }


def candidate(identified):
    """建议使用上管源极均流，明确返回给调用方供复核，绝不自动进入求解。"""

    def selector(p):
        return {k: p[k] for k in ("ref", "pad", "net", "layer", "id")}

    channels = []
    for c in identified["channels"]:
        ends = {
            k: selector(c[k])
            for k in (
                "shunt_in",
                "shunt_out",
                "sense_plus",
                "sense_minus",
                "output",
                "adc",
                "sink",
            )
        }
        sources = [dict(selector(p), weight=1 / len(c["high"])) for p in c["high"]]
        channels.append(
            dict(
                name=c["name"],
                direction=1,
                polarity=c["polarity"],
                sources=sources,
                **ends,
                ohm=c["ohm"],
                evidence=c,
            )
        )
    return {
        "engine": "differential",
        "pcb": identified["pcb"],
        "input_sha256": identified["input_sha256"],
        "channels": channels,
    }
