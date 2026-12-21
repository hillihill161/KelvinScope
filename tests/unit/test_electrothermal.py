import json
import math

import pytest

from kelvinscope.electrothermal import (
    ElectroThermalError,
    boundary_sensitivity,
    check_inputs,
    compare_temperatures,
    run_electrothermal,
    write_results,
)


def source(kind="test"):
    return {"kind": kind, "path": f"{kind}.json", "method": "recorded"}


def complete_config():
    return {
        "material": {
            "rho_ohm_m": 1.72e-8,
            "alpha_per_c": 0.0039,
            "reference_temperature_c": 25,
            "source": source("copper-datasheet"),
        },
        "copper": {"thickness_um": 35, "source": source("stackup")},
        "shunts": [
            {"id": "Rsh", "region": "shunt", "current_a": 2, "resistance_ohm": 0.01, "source": source("shunt")}
        ],
        "components": [{"id": "U1", "region": "board", "heat_w": 0.2, "source": source("component")}],
        "electrical": {"elements": [{"id": "path", "region": "board", "resistance_ohm": 0.02, "current_a": 2}]},
        "mesh": {"element_size_mm": 0.5, "nodes": 3, "elements": 2},
        "thermal": {
            "nodes": [{"id": "board"}, {"id": "shunt"}, {"id": "mount"}],
            "edges": [
                {"from": "board", "to": "shunt", "conductance_w_per_k": 2},
                {"from": "board", "to": "mount", "conductance_w_per_k": 10},
            ],
            "boundaries": [
                {
                    "node": "mount",
                    "type": "convection",
                    "conductance_w_per_k": 5,
                    "source": source("thermal-boundary"),
                }
            ],
            "board": {"material": "FR4", "source": source("board-structure")},
            "mounting": {"material": "aluminium", "source": source("mounting-structure")},
        },
        "ambient": {"temperature_c": 25, "source": source("ambient")},
        "temperature_measurements": [
            {"region": "board", "temperature_c": 25.1, "uncertainty_c": 0.5, "source": source("thermocouple")}
        ],
        "solver": {
            "max_iterations": 40,
            "temperature_tolerance_c": 1e-8,
            "resistance_tolerance_rel": 1e-8,
            "power_tolerance_rel": 1e-8,
            "energy_tolerance_w": 1e-8,
        },
    }


def test_complete_inputs_run_and_record_all_convergence_and_energy_fields():
    result = run_electrothermal(complete_config(), perform_sensitivity=False)

    assert result["status"] == "converged"
    assert result["stop_reason"] == "all_tolerances_met"
    assert len(result["iterations"]) > 1
    round_one = result["iterations"][0]
    assert {
        "mesh",
        "boundary_fluxes",
        "temperature_change_c",
        "resistance_change_rel",
        "power_change_rel",
        "energy_balance_error_w",
    } <= round_one.keys()
    assert abs(result["energy"]["thermal_error_w"]) < 1e-8
    assert result["temperature_comparison"]["status"] == "compared"


def test_missing_inputs_only_returns_controlled_assumption_plan():
    result = run_electrothermal({"material": {"rho_ohm_m": 1.7e-8}})

    assert result["status"] == "blocked"
    assert result["stop_reason"] == "input_incomplete"
    assert "MATERIAL_TEMP_COEFFICIENT" in result["preflight"]["missing"]
    assert "THERMAL_BOUNDARY" in result["preflight"]["missing"]
    assert result["preflight"]["controlled_assumption_plan"]
    assert result["model_boundary"]["safety_claim"] is False


def test_no_heat_source_stays_at_ambient_and_balances_zero_power():
    config = complete_config()
    config["shunts"] = []
    config["components"] = []
    config["electrical"]["elements"] = [{"id": "zero", "region": "board", "resistance_ohm": 0.02, "current_a": 0}]

    result = run_electrothermal(config, perform_sensitivity=False)

    assert result["status"] == "converged"
    assert all(abs(value - 25) < 1e-10 for value in result["temperatures_c"].values())
    assert result["total_power_w"] == 0
    assert result["energy"]["thermal_generated_power_w"] == 0


def test_extreme_boundary_is_stable_and_boundary_sensitivity_is_reported():
    config = complete_config()
    config["thermal"]["boundaries"][0]["conductance_w_per_k"] = 1e9

    result = run_electrothermal(config)
    sensitivity = boundary_sensitivity(complete_config())

    assert result["status"] == "converged"
    assert max(result["temperatures_c"].values()) < 26
    assert sensitivity["status"] == "complete"
    assert len(sensitivity["cases"]) == 3
    assert sensitivity["summary"]["max_temperature_span_c"] > 0


def test_missing_temperature_coefficient_is_a_hard_input_error():
    config = complete_config()
    del config["material"]["alpha_per_c"]

    check = check_inputs(config)
    result = run_electrothermal(config)

    assert check["ready"] is False
    assert "MATERIAL_TEMP_COEFFICIENT" in check["missing"]
    assert result["status"] == "blocked"


def test_divergence_and_nonconvergence_have_explicit_stop_reasons():
    config = complete_config()
    config["electrical"]["elements"] = [{"id": "hot", "region": "board", "resistance_ohm": 1, "voltage_v": 10}]
    config["material"]["alpha_per_c"] = 0.2
    config["solver"] = {"max_iterations": 3, "max_temperature_c": 100, "relaxation": 1}

    result = run_electrothermal(config, perform_sensitivity=False)
    assert result["status"] in {"diverged", "nonconverged", "failed"}
    assert result["stop_reason"] in {"temperature_limit", "iterative_growth", "max_iterations", "THERMAL_RUNAWAY"}

    config["solver"] = {"max_iterations": 1, "temperature_tolerance_c": 0, "resistance_tolerance_rel": 0, "power_tolerance_rel": 0}
    result = run_electrothermal(config, perform_sensitivity=False)
    assert result["status"] == "nonconverged"
    assert result["stop_reason"] == "max_iterations"


def test_power_not_conserved_is_blocked_before_temperature_comparison():
    config = complete_config()

    def bad_electrical(temperatures, _config):
        return {
            "power_by_region_w": {"board": 1.0},
            "resistance_ohm": {"path": 1.0},
            "input_power_w": 2.0,
            "dissipated_power_w": 1.0,
        }

    result = run_electrothermal(config, electrical_solver=bad_electrical, perform_sensitivity=False)
    assert result["status"] == "power_unbalanced"
    assert result["stop_reason"] == "energy_balance"
    assert result["temperature_comparison"]["status"] == "not_run_power_unbalanced"
    assert result["energy"]["electrical_input_power_w"] == 2.0
    assert result["energy"]["electrical_dissipated_power_w"] == 1.0
    assert result["energy"]["electrical_error_w"] == 1.0


def test_fixed_temperature_boundary_conserves_energy_and_matches_analytic_solution():
    config = complete_config()
    config["shunts"] = []
    config["components"] = []
    config["material"]["alpha_per_c"] = 0.0
    config["electrical"]["elements"] = [
        {"id": "path", "region": "board", "resistance_ohm": 0.02, "current_a": 2}
    ]
    config["thermal"]["nodes"] = [{"id": "board"}, {"id": "mount"}]
    config["thermal"]["edges"] = [
        {"from": "board", "to": "mount", "conductance_w_per_k": 10.0}
    ]
    config["thermal"]["boundaries"] = [
        {
            "node": "mount",
            "type": "fixed_temperature",
            "temperature_c": 25.0,
            "source": source("fixed-temp"),
        }
    ]

    result = run_electrothermal(config, perform_sensitivity=False)

    assert result["status"] == "converged"
    assert abs(result["temperatures_c"]["mount"] - 25.0) < 1e-12
    assert abs(result["temperatures_c"]["board"] - 25.008) < 1e-12
    assert abs(result["energy"]["thermal_generated_power_w"] - 0.08) < 1e-12
    assert abs(result["energy"]["thermal_boundary_removed_power_w"] - 0.08) < 1e-12
    assert abs(result["energy"]["thermal_error_w"]) < 1e-12
    fluxes = result["iterations"][-1]["boundary_fluxes"]
    assert fluxes == [{"node": "mount", "type": "fixed_temperature", "power_w": fluxes[0]["power_w"]}]
    assert abs(fluxes[0]["power_w"] - 0.08) < 1e-12

    # 同一节点同时存在固定温度和对流边界时，总散热仍严格守恒。
    config["thermal"]["boundaries"].append(
        {
            "node": "mount",
            "type": "convection",
            "conductance_w_per_k": 5.0,
            "ambient_temperature_c": 20.0,
            "source": source("conv"),
        }
    )
    mixed = run_electrothermal(config, perform_sensitivity=False)
    assert mixed["status"] == "converged"
    assert abs(mixed["energy"]["thermal_boundary_removed_power_w"] - 0.08) < 1e-12
    assert abs(mixed["energy"]["thermal_error_w"]) < 1e-12


def test_first_round_temperature_limit_populates_top_level_state():
    config = complete_config()
    config["solver"] = {"max_iterations": 5, "max_temperature_c": 25.0, "relaxation": 1.0}

    result = run_electrothermal(config, perform_sensitivity=False)

    assert result["status"] == "diverged"
    assert result["stop_reason"] == "temperature_limit"
    assert len(result["iterations"]) == 1
    assert result["temperatures_c"] == result["iterations"][0]["temperatures_c"]
    assert result["energy"]["thermal_generated_power_w"] == result["iterations"][0]["thermal_generated_power_w"]
    assert result["energy"]["thermal_error_w"] == result["iterations"][0]["thermal_energy_error_w"]


def test_temperature_comparison_marks_missing_model_region():
    config = complete_config()
    comparison = compare_temperatures({"temperatures_c": {"board": 25.0}}, config)
    assert comparison["status"] == "compared"
    assert comparison["summary"]["count"] == 1

    config["temperature_measurements"][0]["region"] = "missing"
    comparison = compare_temperatures({"temperatures_c": {"board": 25.0}}, config)
    assert comparison["status"] == "blocked_missing_model_region"
    assert comparison["comparisons"][0]["status"] == "missing_model_region"


def test_electrothermal_outputs_are_separate_files(tmp_path):
    result = run_electrothermal(complete_config(), perform_sensitivity=False)
    output = write_results(tmp_path / "electrothermal", result)

    assert (output / "electrothermal.json").exists()
    assert (output / "preflight.json").exists()
    assert not (output / "dc.json").exists()
    saved = json.loads((output / "electrothermal.json").read_text(encoding="utf-8"))
    assert saved["schema"] == "kelvinscope.electrothermal.1"


def test_thermal_resistance_boundary_matches_equivalent_conductance():
    resistance_config = complete_config()
    resistance_config["thermal"]["boundaries"] = [
        {
            "node": "mount",
            "type": "thermal_resistance",
            "resistance_k_per_w": 0.2,
            "source": source("thermal-resistance"),
        }
    ]
    conductance_config = complete_config()
    conductance_config["thermal"]["boundaries"][0]["conductance_w_per_k"] = 5.0

    resistance_result = run_electrothermal(resistance_config, perform_sensitivity=False)
    conductance_result = run_electrothermal(conductance_config, perform_sensitivity=False)

    assert resistance_result["status"] == conductance_result["status"] == "converged"
    assert resistance_result["temperatures_c"] == conductance_result["temperatures_c"]
    assert resistance_result["energy"] == conductance_result["energy"]


def test_nonpositive_thermal_resistance_is_safely_blocked():
    for value in (0, -1, math.nan):
        config = complete_config()
        config["thermal"]["boundaries"] = [
            {
                "node": "mount",
                "type": "thermal_resistance",
                "resistance_k_per_w": value,
                "source": source("thermal-resistance"),
            }
        ]
        result = run_electrothermal(config, perform_sensitivity=False)
        assert result["status"] == "failed"
        assert result["stop_reason"] == "THERMAL_BOUNDARY"


def test_thermal_resistance_sensitivity_scales_like_conductance():
    resistance_config = complete_config()
    resistance_config["thermal"]["boundaries"] = [
        {
            "node": "mount",
            "type": "thermal_resistance",
            "thermal_resistance_k_per_w": 0.2,
            "source": source("thermal-resistance"),
        }
    ]
    conductance_config = complete_config()
    conductance_config["thermal"]["boundaries"][0]["conductance_w_per_k"] = 5.0

    resistance = boundary_sensitivity(resistance_config)
    conductance = boundary_sensitivity(conductance_config)

    assert resistance["status"] == conductance["status"] == "complete"
    assert resistance["summary"]["scalable_boundary_count"] == 1
    assert resistance["cases"] == conductance["cases"]
    assert resistance["cases"][0]["max_temperature_c"] > resistance["cases"][-1]["max_temperature_c"]


def test_boundary_sensitivity_warm_start_matches_cold_start():
    config = complete_config()
    config["solver"]["relaxation"] = 0.5
    config["thermal"]["boundaries"] = [
        {
            "node": "mount",
            "type": "thermal_resistance",
            "resistance_k_per_w": 0.2,
            "source": source("thermal-resistance"),
        }
    ]
    baseline = run_electrothermal(config, perform_sensitivity=False)
    cold = boundary_sensitivity(config)
    warm = boundary_sensitivity(config, initial_temperature_c=baseline["temperatures_c"])

    assert baseline["status"] == "converged"
    assert [case["factor"] for case in warm["cases"]] == [case["factor"] for case in cold["cases"]]
    assert [case["status"] for case in warm["cases"]] == [case["status"] for case in cold["cases"]]
    for warm_case, cold_case in zip(warm["cases"], cold["cases"]):
        assert warm_case["max_temperature_c"] == pytest.approx(cold_case["max_temperature_c"])
        assert warm_case["total_power_w"] == pytest.approx(cold_case["total_power_w"])


def test_warm_start_requires_adjacent_resistance_and_power_round():
    config = complete_config()
    config["solver"].update(
        temperature_tolerance_c=100.0,
        resistance_tolerance_rel=1e-12,
        power_tolerance_rel=1e-12,
        max_iterations=20,
    )
    baseline = run_electrothermal(config, perform_sensitivity=False)
    warm = run_electrothermal(
        config,
        initial_temperature_c=baseline["temperatures_c"],
        perform_sensitivity=False,
    )

    assert baseline["status"] == warm["status"] == "converged"
    assert len(warm["iterations"]) >= 2
    assert warm["iterations"][0]["resistance_change_rel"] == 0.0
    assert warm["iterations"][0]["power_change_rel"] == 0.0


@pytest.mark.parametrize(
    "boundary_update",
    [
        {"resistance_k_per_w": 0.2, "conductance_w_per_k": 5.0},
        {"resistance_k_per_w": 0.2, "thermal_resistance_k_per_w": 0.3},
        {"resistance_k_per_w": 0.2, "h_w_m2k": 10.0},
    ],
)
def test_thermal_resistance_boundary_rejects_conflicting_parameters(boundary_update):
    config = complete_config()
    boundary = {
        "node": "mount",
        "type": "thermal_resistance",
        "source": source("thermal-resistance"),
        **boundary_update,
    }
    config["thermal"]["boundaries"] = [boundary]

    with pytest.raises(ElectroThermalError, match="THERMAL_BOUNDARY"):
        boundary_sensitivity(config)
    result = run_electrothermal(config, perform_sensitivity=False)
    assert result["status"] == "failed"
    assert result["stop_reason"] == "THERMAL_BOUNDARY"


def test_thermal_resistance_boundary_scales_redundant_equal_aliases():
    config = complete_config()
    config["thermal"]["boundaries"] = [
        {
            "node": "mount",
            "type": "thermal_resistance",
            "resistance_k_per_w": 0.2,
            "thermal_resistance_k_per_w": 0.2,
            "source": source("thermal-resistance"),
        }
    ]

    sensitivity = boundary_sensitivity(config)
    assert sensitivity["status"] == "complete"
    assert [case["status"] for case in sensitivity["cases"]] == [
        "converged",
        "converged",
        "converged",
    ]
