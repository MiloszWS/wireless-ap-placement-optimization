import ast
import json
from pathlib import Path

import pytest

from wapopt.config import ConfigError, config_from_dict
from wapopt.experiments import run_experiment
from wapopt.generator import generate_instance
from wapopt_gui.services import backend_api
from wapopt_gui.state.estimates import estimate_experiment, estimate_network, quick_diagnosis
from wapopt_gui.state.form_model import APType, Algorithm, ExperimentForm, NetworkForm
from wapopt_gui.state.presets import SIZES, network_preset

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("distribution", ["uniform", "clustered"])
def test_presets_match_backend(size, distribution):
    form = network_preset(size, distribution)
    config = config_from_dict(form.to_dict())
    instance = generate_instance(config)
    estimate = estimate_network(form)
    assert (estimate.n, estimate.m) == (len(instance.users), len(instance.candidates))
    assert NetworkForm.from_dict(form.to_dict()) == form


@pytest.mark.parametrize("count", [
    {"mode": "fixed", "n": 7}, {"mode": "density", "density_per_100m2": 1.2},
])
@pytest.mark.parametrize("demand", [
    {"mode": "constant", "value": 4},
    {"mode": "uniform_int", "min": 3, "max": 8},
    {"mode": "uniform", "min": 1.5, "max": 6.5},
    {"mode": "choice", "values": [2, 5, 25], "weights": [0.5, 0.4, 0.1]},
])
@pytest.mark.parametrize("placement", [
    {"mode": "grid", "spacing_m": 15}, {"mode": "grid", "rows": 2, "cols": 4},
    {"mode": "random", "count": 4, "margin_m": 1, "min_distance_m": 1},
    {"mode": "file", "path": "candidates.csv"},
])
@pytest.mark.parametrize("typed", [False, True])
def test_modes_validate_and_estimates_match(tmp_path, count, demand, placement, typed):
    (tmp_path / "candidates.csv").write_text(
        "id,x_m,y_m\none,1,1\ntwo,2,2\n", encoding="utf-8"
    )
    data = network_preset("micro").to_dict()
    data["users"]["count"] = count
    data["users"]["demand_mbps"] = demand
    data["candidates"]["placement"] = placement
    if typed:
        data["candidates"] = {"placement": placement, "types": [
            {"name": "a", "share": 0.5, "radius_m": 18, "capacity_mbps": 120, "cost": 1},
            {"name": "b", "share": 0.5, "radius_m": 25, "capacity_mbps": 300, "cost": 2},
        ]}
    form = NetworkForm.from_dict(data, source_dir=tmp_path)
    if placement["mode"] == "file":
        with pytest.raises(ValueError, match="load candidate count"):
            estimate_network(form)
        candidate_count = backend_api.candidate_count(form.to_dict(), source_dir=tmp_path)
        file_counts = {(tmp_path / "candidates.csv").resolve(): candidate_count}
    else:
        file_counts = {}
    estimate = estimate_network(form, file_counts=file_counts)
    instance = generate_instance(config_from_dict(form.to_dict(), source_dir=tmp_path))
    assert (estimate.n, estimate.m) == (len(instance.users), len(instance.candidates))
    assert NetworkForm.from_dict(form.to_dict(), source_dir=tmp_path) == form


def test_editing_types_and_backend_errors():
    form = network_preset("micro")
    form.candidates.radius_m = form.candidates.capacity_mbps = form.candidates.cost = None
    form.candidates.types = [APType("a", 0.4, 18, 120, 1),
                             APType("b", 0.6, 25, 300, 2.5)]
    config_from_dict(form.to_dict())
    form.candidates.types[0].share = 0.2
    with pytest.raises(ConfigError, match="shares must sum"):
        form.to_dict()
    data = network_preset("small").to_dict()
    data["users"]["surprise"] = 1
    with pytest.raises(ConfigError, match="users.surprise"):
        NetworkForm.from_dict(data)


def test_quick_diagnosis():
    form = network_preset("small")
    result = quick_diagnosis(form)
    assert result.mean_demand_mbps == 5.5
    assert result.total_demand_mbps == 32 * 5.5
    assert result.estimated_capacity_mbps == 12 * 120
    assert result.grid_covered is True
    form.candidates.radius_m = 2
    assert quick_diagnosis(form).grid_covered is False
    form.candidates.radius_m = form.candidates.capacity_mbps = form.candidates.cost = None
    form.candidates.types = [APType("a", 0.5, 2, 120, 1),
                             APType("b", 0.5, 18, 300, 2)]
    assert quick_diagnosis(form).grid_covered is None


@pytest.mark.parametrize("path", sorted((ROOT / "backend/configs/scenarios").glob("*.json")))
def test_scenario_round_trip(path):
    form = NetworkForm.load(path)
    assert NetworkForm.from_dict(form.to_dict(), source_dir=path.parent) == form


@pytest.mark.parametrize("path", sorted((ROOT / "backend/configs/experiments").glob("*.json")))
def test_experiment_round_trip(path):
    form = ExperimentForm.load(path)
    data = form.to_dict()
    assert ExperimentForm.from_dict(data, source_dir=path.parent) == form
    assert estimate_experiment(form).runs > 0


def test_estimates_match_actual_sweeps_and_runs(tmp_path):
    form = ExperimentForm(
        "sweep", [network_preset("micro")], 0, 2, [Algorithm("greedy")],
        sweep={"area": [{"width_m": 30, "height_m": 20},
                        {"width_m": 45, "height_m": 30}],
               "users.distribution.mode": ["uniform", "clustered"]},
        source_dir=tmp_path,
    )
    estimate = estimate_experiment(form)
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(form.to_dict()), encoding="utf-8")
    events = []
    summary = run_experiment(path, tmp_path / "results", progress=events.append)
    generated = [event for event in events if event["event"] == "instance_generated"]
    assert (estimate.combinations, estimate.instances, estimate.runs) == (4, 8, 8)
    assert len(generated) == estimate.instances
    assert len([e for e in events if e["event"] == "run_finished"]) == estimate.runs
    assert {(e["n"], e["m"]) for e in generated} == {
        (n.n, n.m) for n in estimate.networks
    }
    assert summary.exists()
    form.algorithms.append(Algorithm("exact"))
    assert estimate_experiment(form).warnings
    assert form.algorithms[-1].name == "exact"


def test_common_time_and_invalid_experiment():
    form = ExperimentForm("test", [network_preset("micro")], 0, 1,
                          [Algorithm("greedy"), Algorithm("hybrid")], time_limit_s=2)
    data = form.to_dict()
    assert data["time_limit_s"] == 2
    assert ExperimentForm.from_dict(data).to_dict() == data
    form.algorithms[0].params["time_limit_s"] = 3
    with pytest.raises(ConfigError, match="time_limit_s"):
        form.to_dict()
    data["unsupported"] = True
    with pytest.raises(ConfigError, match="unsupported"):
        ExperimentForm.from_dict(data)
    form.algorithms = []
    with pytest.raises(ConfigError, match="algorithms"):
        form.to_dict()


def test_embedded_relative_csv_requires_matching_source_directory(tmp_path):
    data = network_preset("micro").to_dict()
    data["candidates"]["placement"] = {"mode": "file", "path": "candidates.csv"}
    network = NetworkForm.from_dict(data, source_dir=tmp_path / "source")
    form = ExperimentForm("test", [network], 0, 1, [Algorithm("greedy")],
                          source_dir=tmp_path / "target")
    with pytest.raises(ValueError, match="different base directory"):
        form.to_dict()
    form.source_dir = network.source_dir
    assert form.to_dict()["base_scenario"]["candidates"]["placement"]["path"] == "candidates.csv"


def test_backend_bridge_and_import_boundaries():
    form = network_preset("micro")
    instance = backend_api.generate(form.to_dict())
    assert backend_api.precheck(instance)["status"] in {"unknown", "infeasible"}
    assert "greedy" in backend_api.algorithm_names()
    run = backend_api.solve(instance, "greedy", {"time_limit_s": 1})
    assert run["instance_id"] == instance["instance_id"]
    assert backend_api.check_solution(instance, run) == run["solution"]
    assert json.loads(backend_api.instance_json(instance)) == instance
    assert json.loads(backend_api.solution_json(instance, run)) == run["solution"]
    assert backend_api.solution_report(instance, run) == run["validation"]
    for path in (ROOT / "frontend/src/wapopt_gui").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            modules = ([item.name for item in node.names] if isinstance(node, ast.Import)
                       else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            if path.name != "backend_api.py":
                assert all(name.split(".")[0] != "wapopt" for name in modules)
            if path.parent.name == "state":
                assert all(name.split(".")[0] != "nicegui" for name in modules)
