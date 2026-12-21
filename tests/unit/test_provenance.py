"""关键参数来源摘要的最小契约。"""

from kelvinscope.provenance import SOURCE_CATEGORIES, build_source_summary, source_html


def config():
    return {
        "engine": "differential",
        "pcb": "PCB1",
        "rho_ohm_m": 1.75e-8,
        "via_plating_um": 20,
        "stackup": [
            {"layer": 1, "z_mm": 0, "thickness_um": 35},
            {"layer": 2, "z_mm": 1.5, "thickness_um": 35},
        ],
        "channels": [
            {
                "name": "A",
                "ohm": 0.005,
                "direction": 1,
                "polarity": 1,
                "sources": [{"ref": "J1", "pad": "1", "net": "IN"}],
                "sink": {"ref": "J2", "pad": "1", "net": "OUT"},
                "shunt_in": {
                    "ref": "R1",
                    "pad": "1",
                    "net": "IN",
                    "contact_mm": [-0.35, 0, 1, 2.4],
                },
                "shunt_out": {"ref": "R1", "pad": "2", "net": "OUT"},
                "sense_plus": {"ref": "U1", "pad": "8", "net": "IN"},
                "sense_minus": {"ref": "U1", "pad": "1", "net": "OUT"},
            }
        ],
        "cases_a": [{"A": 1}],
    }


def board():
    return {
        "pads": [
            {"id": "r1-1", "ref": "R1", "num": "1", "net": "IN"},
            {"id": "r1-2", "ref": "R1", "num": "2", "net": "OUT"},
        ],
        "shunts": [{"ref": "R1", "resistance_ohm": 0.005}],
        "pour_checks": [{"accepted": True}],
        "pour_proof": {"sha256": "proof"},
        "edit_version": "4.1.126",
    }


def by_key(summary):
    return {item["key"]: item for item in summary["parameters"]}


def test_summary_keeps_value_unit_source_and_basis_for_every_parameter():
    values = by_key(build_source_summary(board(), config(), state={"confirmed": True}))
    assert {item["source"] for item in values.values()} <= set(SOURCE_CATEGORIES)
    assert values["copper_thickness"]["source"] == "user"
    assert values["resistivity"]["source"] == "user"
    assert values["shunt_resistance"]["source"] == "extracted"
    assert values["pour_proof"]["source"] == "extracted"
    for item in values.values():
        assert item["label"] and item["unit"] and item["basis"]


def test_missing_inputs_are_never_marked_extracted():
    values = by_key(build_source_summary(config={}))
    assert values["copper_thickness"]["source"] == "missing"
    assert values["resistivity"]["source"] == "missing"
    assert values["current_inlet"]["source"] == "missing"
    assert values["via_plating"]["source"] == "missing"
    assert values["pour_proof"]["source"] == "missing"
    assert "不可确认" in values["copper_thickness"]["impact"]
    assert all(item["source"] != "extracted" for item in values.values())


def test_unconfirmed_config_is_assumption():
    cfg = config()
    cfg["origins"] = {"assumed": "测试中显式声明的模型假设"}
    values = by_key(build_source_summary(config=cfg))
    assert values["copper_thickness"]["source"] == "assumption"
    assert values["resistivity"]["source"] == "assumption"
    assert values["resistivity"]["basis"] == "测试中显式声明的模型假设"


def test_source_html_renders_nested_summary_rows_and_labels():
    summary = build_source_summary(board(), config(), state={"confirmed": True})
    page = source_html(summary)
    assert page.count("<tr>") == len(summary["parameters"]) + 1
    assert "铜厚" in page and "用户输入/确认" in page
    assert "分流电阻值" in page and "工程提取" in page
    assert "原始值" in page and "转换依据" in page and "来源对象 / 用户记录" in page


def test_partial_channels_preserve_valid_siblings_and_name_each_missing_input():
    from copy import deepcopy

    from kelvinscope.gui.preparation import summarize
    from kelvinscope.source_display import display_items

    cfg = config()
    cfg["origins"] = {"assumed": "演示参数"}
    good = cfg["channels"][0]
    for role in ("sink", "shunt_in", "shunt_out", "sense_plus", "sense_minus"):
        good[role]["layer"] = 1
    good["sources"][0].update(layer=1, weight=1)
    bad = deepcopy(good)
    bad.update(name="B", sources=[], sink={})
    for key in ("sense_minus", "ohm", "polarity"):
        del bad[key]
    cfg["channels"].append(bad)
    summary = build_source_summary(board(), cfg)
    values = by_key(summary)
    for key in (
        "sampling_terminal",
        "shunt_resistance",
        "sampling_polarity",
        "current_inlet",
        "current_outlet",
    ):
        assert values[key]["source"] == "missing"
        assert values[key]["missing_fields"][0].startswith("B · ")
    records = list(display_items(summary))
    assert all(r["source"] != "missing" for r in records if r.get("channel") == "A")
    assert any(
        r["role"] == "sense_plus" and r["source"] != "missing"
        for r in records
        if r.get("channel") == "B"
    )
    assert values["test_conditions"]["missing_fields"] == ["工况 1 · B"]
    r = next(
        r for r in records if r.get("role") == "sense_minus" and r["channel"] == "B"
    )
    assert r["value"] is None and r["raw_value"] is None
    assert "差分电压" in r["impact"] and r["source_object"]["record"].endswith(
        "1.sense_minus"
    )
    assert "B · 负取样端" in source_html(summary)
    rows = summarize(board(), state={"config": cfg})["items"]
    assert any(
        r.get("label") == "缺失" and "B" in r["location"] and r["subject"] == "负取样端"
        for r in rows
    )


def test_display_only_conductive_layers_and_escape_user_text():
    from kelvinscope.source_display import format_source_detail, source_preview

    b = board() | {
        "stack": [1, 2],
        "layers": [{"id": i, "physical": {"zIndex": i * 10}} for i in range(1, 100)],
    }
    cfg = config()
    cfg["channels"][0]["name"] = "<b>通道</b>"
    summary = build_source_summary(b, cfg)
    items = by_key(summary)
    stack = items["engineering_layer_stack"]
    assert source_preview(stack) == "L1 → L2"
    assert [r["layer"] for r in stack["raw_value"]] == [1, 2]
    assert "L99" not in format_source_detail(stack)
    assert "1.5 mm" in source_preview(items["layer_spacing"])
    assert "L1  35 µm" in source_preview(items["copper_thickness"])
    assert not set("[]{}") & set(format_source_detail(items["copper_thickness"]))
    page = source_html(summary)
    assert "<b>通道</b>" not in page and "&lt;b&gt;通道" in page


def test_no_false_match_by_resistance_and_no_inferred_missing_layer():
    cfg = config()
    del cfg["stackup"][1]["thickness_um"]
    for key in ("shunt_in", "shunt_out"):
        cfg["channels"][0][key].pop("ref")
    params = by_key(build_source_summary(board(), cfg))
    assert params["shunt_resistance"]["source"] == "user"
    assert params["copper_thickness"]["source"] == "missing"
    assert params["copper_thickness"]["value"][0]["value"] == 35
    assert params["contact_area"]["records"][1]["source"] == "assumption"
    assert params["contact_area"]["records"][1]["raw_value"] is None
