import json
from pathlib import Path

from tools.benchmark import CASES_FILE, quality_summary, source_fingerprint


def test_public_benchmark_manifest_covers_required_scenarios_and_excludes_private():
    manifest = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in manifest["cases"]}

    assert {
        "analytic-copper-bar",
        "dual-channel-crosstalk",
        "multilayer-via-adaptive-b41",
        "kelvin-shunt-showcase-solve",
        "kelvin-shunt-showcase-optimization",
        "b41-showcase-optimization",
    } <= cases.keys()
    assert "foc-r02" not in cases
    assert "adaptive-refinement" in cases["multilayer-via-adaptive-b41"]["tags"]
    assert all(Path(case["input"]).parts[0] == "examples" for case in cases.values())


def test_quality_summary_retains_values_and_explains_missing_evidence():
    result = {
        "status": "stable",
        "levels": [
            {
                "max_kcl_per_a": 2e-12,
                "imbalance_per_a": 3e-12,
                "power_relative_error": 4e-12,
                "max_difference_a": 5e-12,
                "relative_change": 0.001,
            }
        ],
        "diagnostics": [],
    }

    quality = quality_summary(result)
    assert quality["kcl_max_per_a"] == 2e-12
    assert quality["port_current_balance_max_per_a"] == 3e-12
    assert quality["power_relative_error_max"] == 4e-12
    assert quality["superposition_max_a"] == 5e-12
    assert quality["analytical_relative_error"] is None
    assert quality["unavailable_reasons"]["analytical_relative_error"]
    assert quality["attribution_closure_max_ma_per_a"] is None
    assert quality["candidate_order"] is None


def test_source_fingerprint_is_sha256():
    value = source_fingerprint()
    assert len(value) == 64
    assert set(value) <= set("0123456789abcdef")
