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
    values = by_key(
        build_source_summary(board(), config(), state={"confirmed": True})
    )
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
