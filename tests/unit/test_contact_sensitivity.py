"""Contact sensitivity evidence gate tests."""

import pytest

from kelvinscope.dc.contact_sensitivity import (
    ContactSensitivityBlocked,
    assess_evidence,
    blocked_result,
    require_scan_ready,
    validate_scan_config,
)


def _evidence(records=None):
    return {
        "schema": "kelvinscope.contact_evidence.1",
        "terminals": ["R19.1", "R19.2"],
        "required_parameters": [
            "weld_contact_area",
            "terminal_position",
            "contact_resistance",
        ],
        "records": records or [],
    }


def test_assumptions_and_nominal_resistance_do_not_open_gate():
    evidence = _evidence(
        [
            {
                "parameter": "weld_contact_area",
                "terminal": "R19.1",
                "value": [1.0, 2.5],
                "unit": "mm2",
                "measured": False,
                "method": "contact_mm",
                "uncertainty": None,
                "source": {"kind": "assumption", "path": "config.json", "sha256": "x"},
            },
            {
                "parameter": "contact_resistance",
                "terminal": "R19.1",
                "value": 0.0005,
                "unit": "ohm",
                "measured": False,
                "method": "datasheet_nominal_shunt",
                "uncertainty": None,
                "source": {"kind": "nominal", "path": "config.json", "sha256": "x"},
            },
        ]
    )
    assessment = assess_evidence(evidence)
    assert assessment["ready"] is False
    assert assessment["status"] == "blocked_missing_evidence"
    assert {item["parameter"] for item in assessment["missing"]} == {
        "weld_contact_area",
        "terminal_position",
        "contact_resistance",
    }
    with pytest.raises(ContactSensitivityBlocked):
        require_scan_ready(assessment)


def test_scan_ranges_are_rejected_while_evidence_is_missing():
    assessment = assess_evidence(_evidence())
    config = {
        "schema": "kelvinscope.contact_sensitivity.1",
        "parameter_ranges": {"contact_resistance": {"min": 0, "max": 1e-3, "unit": "ohm"}},
    }
    with pytest.raises(ContactSensitivityBlocked):
        validate_scan_config(config, assessment)


def test_blocked_result_has_no_numeric_cases_or_recommendations():
    evidence = _evidence()
    assessment = assess_evidence(evidence)
    result = blocked_result(
        evidence=evidence,
        assessment=assessment,
        baseline={"path": "baseline/dc.json", "status": "preserved"},
    )
    assert result["status"] == "blocked_missing_evidence"
    assert result["quantitative_scan"] == "not_run"
    assert result["results"] == []
    assert result["recommendations"] == []
    assert result["checks"]["grid_stability"] == "not_run"


def test_measured_record_must_cover_each_terminal_and_include_provenance():
    records = []
    for terminal in ("R19.1", "R19.2"):
        records.extend(
            [
                {
                    "parameter": "weld_contact_area",
                    "terminal": terminal,
                    "value": 1.0,
                    "unit": "mm2",
                    "measured": True,
                    "method": "xray",
                    "uncertainty": 0.1,
                    "temperature": {"value": 25, "unit": "degC"},
                    "test_conditions": "reflowed board, optical fixture",
                "source": {"kind": "measurement", "path": "xray.csv", "sha256": "0" * 64},
                },
                {
                    "parameter": "terminal_position",
                    "terminal": terminal,
                    "value": [0.0, 0.0],
                    "unit": "mm",
                    "measured": True,
                    "method": "optical_metrology",
                    "uncertainty": 0.02,
                    "temperature": {"value": 25, "unit": "degC"},
                    "test_conditions": "reflowed board, optical fixture",
                    "source": {"kind": "measurement", "path": "coords.csv", "sha256": "0" * 64},
                },
                {
                    "parameter": "contact_resistance",
                    "terminal": terminal,
                    "value": 1e-5,
                    "unit": "ohm",
                    "measured": True,
                    "method": "four_wire",
                    "uncertainty": 1e-6,
                    "temperature": {"value": 25, "unit": "degC"},
                    "test_conditions": "10 mA DC, four-wire Kelvin fixture",
                    "source": {"kind": "measurement", "path": "kelvin.csv", "sha256": "0" * 64},
                },
            ]
        )
    assessment = assess_evidence(_evidence(records))
    assert assessment["ready"] is True
    require_scan_ready(assessment)


def test_contact_sensitivity_cli_requires_explicit_paths():
    from tools.contact_sensitivity import main

    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2

