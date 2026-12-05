import csv
import json

import pytest

from wapopt.experiments import run_experiment
from wapopt_gui.services import backend_api
from wapopt_gui.state.estimates import estimate_experiment
from wapopt_gui.state.experiment_editor import ExperimentEditor, generate_range
from wapopt_gui.state.form_model import ExperimentForm
from wapopt_gui.state.presets import network_preset


@pytest.mark.parametrize(("parameter", "values", "check"), [
    ("density", ["1,5", "2"], lambda s: s["users"]["count"]["density_per_100m2"]),
    ("users", ["2", "3"], lambda s: s["users"]["count"]["n"]),
    ("area", ["30×20", "45x30"], lambda s: s["area"]["width_m"]),
    ("candidates", ["2", "3"], lambda s: s["candidates"]["placement"]["count"]),
    ("spacing", ["15", "20"], lambda s: s["candidates"]["placement"]["spacing_m"]),
    ("sigma", ["2", "3"], lambda s: s["users"]["distribution"]["sigma_m"]),
    ("share", ["20", "80"], lambda s: s["users"]["distribution"]["cluster_share"]),
])
def test_sweep_crosses_both_distributions(tmp_path, parameter, values, check):
    scenario = network_preset("micro").to_dict()
    editor = ExperimentEditor(parameter=parameter, values=values,
                              distributions=["uniform", "clustered"], seed_count=2)
    config = editor.to_dict(scenario, source_dir=tmp_path)
    variants = backend_api.scenario_variants(config, source_dir=tmp_path)
    assert len(variants) == 4
    assert {s["users"]["distribution"]["mode"] for s, _ in variants} == {
        "uniform", "clustered"}
    assert len({check(s) for s, _ in variants}) == 2
    estimate = estimate_experiment(ExperimentForm.from_dict(config, source_dir=tmp_path))
    assert (estimate.combinations, estimate.instances, estimate.runs) == (4, 8, 8)


def test_actual_experiment_distributions_and_area_sweep(tmp_path):
    scenario = network_preset("micro").to_dict()
    scenario["users"]["count"] = {"mode": "fixed", "n": 2}
    scenario["candidates"]["placement"] = {"mode": "grid", "rows": 1, "cols": 1}
    scenario["candidates"]["radius_m"] = 100
    editor = ExperimentEditor(parameter="area", values=["30x20", "45x30"],
                              distributions=["uniform", "clustered"], seed_count=2)
    config = editor.to_dict(scenario, source_dir=tmp_path)
    path = tmp_path / "input.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 8
    assert {(r["distribution"], r["sweep_area"], r["seed"]) for r in rows} == {
        (distribution, area, seed)
        for distribution in ("uniform", "clustered")
        for area in ("30x20", "45x30")
        for seed in ("0", "1")
    }


def test_decimal_range_and_editor_validation(tmp_path):
    assert generate_range("0,1", "0,3", "0,1") == ["0.1", "0.2", "0.3"]
    for args in [("1", "2", "0"), ("2", "1", "1"), ("0", "10001", "1"),
                 ("0", "1e999999", "1")]:
        with pytest.raises(ValueError):
            generate_range(*args)
    base = network_preset("micro").to_dict()
    for editor in (
        ExperimentEditor(seed_count=101),
        ExperimentEditor(algorithms={}),
        ExperimentEditor(distributions=[]),
        ExperimentEditor(parameter="area", values=["5"]),
        ExperimentEditor(name="../outside"),
    ):
        with pytest.raises(ValueError):
            editor.to_dict(base, source_dir=tmp_path)
    assert base["users"]["distribution"]["mode"] == "uniform"


def test_advanced_parameters_and_common_limit(tmp_path):
    editor = ExperimentEditor(algorithms={
        "greedy": {"criterion": "demand"},
        "hybrid": {"max_iterations": 3, "max_pair_moves": 4},
    }, time_limit_s=2.5)
    config = editor.to_dict(network_preset("large").to_dict(), source_dir=tmp_path)
    assert config["time_limit_s"] == 2.5
    assert config["algorithms"] == [
        {"name": "greedy", "params": {"criterion": "demand"}},
        {"name": "hybrid", "params": {"max_iterations": 3, "max_pair_moves": 4}},
    ]


def test_all_registered_algorithms_remain_available_on_large_network(tmp_path):
    names = backend_api.algorithm_names()
    editor = ExperimentEditor(algorithms={name: {} for name in names})
    config = editor.to_dict(network_preset("large").to_dict(), source_dir=tmp_path)
    assert [entry["name"] for entry in config["algorithms"]] == list(names)
    estimate = estimate_experiment(ExperimentForm.from_dict(config, source_dir=tmp_path))
    assert estimate.runs == 20 * len(names)
    if "exact" in names:
        assert estimate.warnings


@pytest.mark.parametrize("distributions", [["uniform"], ["uniform", "clustered"]])
def test_experiment_distribution_does_not_replace_network(tmp_path, distributions):
    scenario = network_preset("micro", "clustered").to_dict()
    editor = ExperimentEditor(distributions=distributions)
    config = editor.to_dict(scenario, source_dir=tmp_path)
    assert config["base_scenario"] == scenario
    variants = backend_api.scenario_variants(config, source_dir=tmp_path)
    assert {item["users"]["distribution"]["mode"] for item, _ in variants} == set(distributions)
