import copy
import csv
import json
import subprocess
import sys
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from wapopt.config import load_config
from wapopt.experiments import run_experiment
from wapopt.generator import generate_instance
from wapopt.instance import load_instance
from wapopt.solution import Solution
from wapopt.validation import validate_solution


ROOT = Path(__file__).resolve().parents[1]


def set_path(data, path, value):
    parts = path.split(".")
    for part in parts[:-1]:
        data = data[part]
    data[parts[-1]] = value


@pytest.mark.parametrize(("overrides", "edits"), [
    (["scenario=\"changed\"", "seed=11", "area.width_m=70", "area.height_m=50"],
     {"scenario": "changed", "seed": 11, "area.width_m": 70, "area.height_m": 50}),
    (["users.count.density_per_100m2=0.5"],
     {"users.count.density_per_100m2": 0.5}),
    (['users.count.mode="fixed"', "users.count.n=5"],
     {"users.count": {"mode": "fixed", "n": 5}}),
    (['users.distribution.mode="clustered"', "users.distribution.cluster_count=2",
      "users.distribution.cluster_share=0.5", "users.distribution.sigma_m=3",
      "users.distribution.centers=[[10,10],[20,20]]",
      "users.distribution.max_attempts_per_point=200"],
     {"users.distribution": {"mode": "clustered", "cluster_count": 2,
                             "cluster_share": 0.5, "sigma_m": 3,
                             "centers": [[10, 10], [20, 20]],
                             "max_attempts_per_point": 200}}),
    (['users.demand_mbps.mode="constant"', "users.demand_mbps.value=2"],
     {"users.demand_mbps": {"mode": "constant", "value": 2}}),
    (['users.demand_mbps.mode="uniform"', "users.demand_mbps.min=1",
      "users.demand_mbps.max=2"],
     {"users.demand_mbps": {"mode": "uniform", "min": 1, "max": 2}}),
    (["users.demand_mbps.min=2", "users.demand_mbps.max=4"],
     {"users.demand_mbps.min": 2, "users.demand_mbps.max": 4}),
    (['users.demand_mbps.mode="choice"', "users.demand_mbps.values=[2,5]",
      "users.demand_mbps.weights=[1,3]"],
     {"users.demand_mbps": {"mode": "choice", "values": [2, 5], "weights": [1, 3]}}),
    (["candidates.placement.spacing_m=20", "candidates.radius_m=30",
      "candidates.capacity_mbps=150", "candidates.cost=2"],
     {"candidates.placement.spacing_m": 20, "candidates.radius_m": 30,
      "candidates.capacity_mbps": 150, "candidates.cost": 2}),
    (["candidates.placement.rows=2", "candidates.placement.cols=3"],
     {"candidates.placement": {"mode": "grid", "rows": 2, "cols": 3}}),
    (['candidates.placement.mode="random"', "candidates.placement.count=5",
      "candidates.placement.margin_m=1", "candidates.placement.min_distance_m=2",
      "candidates.placement.max_attempts=100"],
     {"candidates.placement": {"mode": "random", "count": 5, "margin_m": 1,
                               "min_distance_m": 2, "max_attempts": 100}}),
    (['candidates.placement.mode="file"', 'candidates.placement.path="points.csv"'],
     {"candidates.placement": {"mode": "file", "path": "points.csv"}}),
    (['candidates.types=[{"name":"a","share":0.5,"radius_m":5,'
      '"capacity_mbps":20,"cost":2},{"name":"b","share":0.5,'
      '"radius_m":8,"capacity_mbps":40,"cost":3}]'],
     {"candidates": {"placement": {"mode": "grid", "spacing_m": 15},
                     "types": [
                         {"name": "a", "share": 0.5, "radius_m": 5,
                          "capacity_mbps": 20, "cost": 2},
                         {"name": "b", "share": 0.5, "radius_m": 8,
                          "capacity_mbps": 40, "cost": 3}]}}),
])
def test_overrides_match_equivalent_json_and_generated_instance(
    base_config, tmp_path, overrides, edits
):
    (tmp_path / "points.csv").write_text("id,x_m,y_m\ns0,5,5\ns1,10,10\n",
                                         encoding="utf-8")
    base_path, edited_path = tmp_path / "base.json", tmp_path / "edited.json"
    base_path.write_text(json.dumps(base_config), encoding="utf-8")
    edited = copy.deepcopy(base_config)
    for path, value in edits.items():
        set_path(edited, path, value)
    edited_path.write_text(json.dumps(edited), encoding="utf-8")
    overridden = load_config(base_path, overrides)
    direct = load_config(edited_path)
    assert overridden.to_dict() == direct.to_dict()
    a = generate_instance(overridden).to_dict()
    b = generate_instance(direct).to_dict()
    a["metadata"].pop("created_at")
    b["metadata"].pop("created_at")
    assert a == b


def make_experiment(tmp_path, base_config):
    base_config["candidates"]["placement"] = {"mode": "grid", "rows": 1, "cols": 2}
    base_config["candidates"]["radius_m"] = 100
    base_config["candidates"]["cost"] = 2
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps(base_config), encoding="utf-8")
    experiment = {
        "name": "contract", "base_scenario": str(scenario),
        "seeds": {"start": 10, "count": 2},
        "sweep": {"users.count.density_per_100m2": [0.1, 0.2],
                  "users.distribution.mode": ["uniform", "clustered"]},
        "algorithms": [{"name": "exact"}, {"name": "greedy"}],
    }
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(experiment), encoding="utf-8")
    return path


@pytest.mark.parametrize("exact_status", ["optimal", "feasible", "timeout"])
def test_experiment_saved_instances_cartesian_gaps_and_partial_resume(
    tmp_path, base_config, monkeypatch, exact_status
):
    import wapopt.experiments as module

    path = make_experiment(tmp_path, base_config)
    calls = []
    real_solve = module.solve_checked

    def controlled_solve(instance, algorithm, params, **kwargs):
        stored = list((tmp_path / "out" / "contract").glob("*/instances/*.json"))
        matches = [load_instance(p) for p in stored
                   if load_instance(p).instance_id == instance.instance_id]
        assert matches and instance == matches[0]
        calls.append((instance.instance_id, algorithm))
        result = real_solve(instance, algorithm, params, **kwargs)
        if algorithm == "exact":
            return replace(result, status=exact_status)
        solution = Solution([c.id for c in instance.candidates],
                            {u.id: instance.candidates[0].id for u in instance.users})
        report = validate_solution(instance, solution)
        assert report.valid
        return replace(result, solution=solution, validation=report,
                       cost=report.cost, n_active=2)

    monkeypatch.setattr(module, "solve_checked", controlled_solve)
    summary = run_experiment(path, tmp_path / "out")
    with summary.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    expected = {(str(seed), str(density), distribution, algorithm)
                for seed in (10, 11) for density in (0.1, 0.2)
                for distribution in ("uniform", "clustered")
                for algorithm in ("exact", "greedy")}
    assert {(r["seed"], r["density_per_100m2"], r["distribution"], r["algorithm"])
            for r in rows} == expected
    assert len(rows) == len(calls) == 16
    assert all(v == 1 for v in Counter(calls).values())
    assert len(list((summary.parent / "instances").glob("*.json"))) == 8
    for row in rows:
        assert row["valid"] == "True"
        if exact_status == "optimal":
            assert float(row["optimal_cost"]) == 2
            assert float(row["gap_pct"]) == (0 if row["algorithm"] == "exact" else 100)
        else:
            assert not row["optimal_cost"] and not row["gap_pct"]
    missing = next((summary.parent / "runs").glob("*-greedy.json"))
    missing.unlink()
    calls.clear()
    monkeypatch.setattr(module, "generate_instance", lambda *_: pytest.fail("regenerated"))
    assert run_experiment(path, tmp_path / "out", resume=True) == summary
    assert len(calls) == 1 and calls[0][1] == "greedy"


def test_cli_experiment_and_summarize_with_resume(tmp_path, base_config):
    path = make_experiment(tmp_path, base_config)

    def cli(*args):
        return subprocess.run([sys.executable, "-m", "wapopt.cli", *map(str, args)],
                              cwd=ROOT, capture_output=True, text=True, timeout=60)

    first = cli("experiment", "--config", path, "--out", tmp_path / "out")
    assert first.returncode == 0, first.stderr
    summary = Path(first.stdout.strip())
    before = {p.name: p.read_bytes() for p in (summary.parent / "runs").glob("*.json")}
    again = cli("experiment", "--config", path, "--out", tmp_path / "out", "--resume")
    assert again.returncode == 0, again.stderr
    assert Path(again.stdout.strip()) == summary
    assert {p.name: p.read_bytes() for p in (summary.parent / "runs").glob("*.json")} == before
    plots = tmp_path / "plots"
    result = cli("summarize", "--results", summary.parent, "--out", plots)
    assert result.returncode == 0, result.stderr
    assert len(list(plots.glob("*.png"))) == 5


def test_cli_generate_applies_multiple_json_overrides(tmp_path, base_config):
    scenario, output = tmp_path / "base.json", tmp_path / "instance.json"
    scenario.write_text(json.dumps(base_config), encoding="utf-8")
    overrides = [
        'scenario="cli_test"', "area.width_m=70", "area.height_m=50",
        'users.count.mode="fixed"', "users.count.n=8",
        'users.distribution.mode="clustered"', "users.distribution.cluster_count=2",
        "users.distribution.cluster_share=0.5", "users.distribution.sigma_m=2",
        'users.demand_mbps.mode="choice"', "users.demand_mbps.values=[2,5]",
        "users.demand_mbps.weights=[0,1]",
        'candidates.placement.mode="random"', "candidates.placement.count=3",
        "candidates.radius_m=7", "candidates.capacity_mbps=40", "candidates.cost=3",
    ]
    args = [sys.executable, "-m", "wapopt.cli", "generate", "--config", str(scenario),
            "--seed", "7", "--out", str(output)]
    for override in overrides:
        args.extend(("--set", override))
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    instance = load_instance(output)
    assert (instance.area.width_m, instance.area.height_m) == (70, 50)
    assert instance.metadata["scenario"] == "cli_test" and instance.metadata["seed"] == 7
    assert len(instance.users) == 8 and len(instance.candidates) == 3
    assert Counter(user.cluster for user in instance.users) == {0: 2, 1: 2, None: 4}
    assert {u.demand_mbps for u in instance.users} == {5}
    assert {(c.radius_m, c.capacity_mbps, c.cost) for c in instance.candidates} == {
        (7, 40, 3)}
    bad = subprocess.run(
        [sys.executable, "-m", "wapopt.cli", "generate", "--config", str(scenario),
         "--set", "area.width_m=-1", "--out", str(tmp_path / "bad.json")],
        cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert bad.returncode == 1 and "area.width_m" in bad.stderr
    assert "Traceback" not in bad.stderr and not (tmp_path / "bad.json").exists()


def test_algorithm_cannot_report_an_invalid_solution_as_success(base_config, monkeypatch):
    import wapopt.algorithms.greedy as greedy
    from wapopt.config import config_from_dict

    instance = generate_instance(config_from_dict(base_config))
    bad = Solution([instance.candidates[0].id],
                   {u.id: instance.candidates[0].id for u in instance.users})
    assert not validate_solution(instance, bad).valid
    monkeypatch.setattr(greedy, "_construct", lambda *_: ("feasible", bad))
    result = greedy.solve_greedy(instance)
    assert result.status == "error" and result.solution is None
    assert not result.validation.valid and "invalid solution" in result.stats["error"]


def test_gap_percentage_stays_finite_for_large_valid_costs(tmp_path, base_config, monkeypatch):
    import wapopt.experiments as module

    base_config["candidates"] = {
        "placement": {"mode": "grid", "rows": 1, "cols": 3},
        "types": [
            {"name": "big", "share": 2 / 3, "radius_m": 100,
             "capacity_mbps": 120, "cost": 5e307},
            {"name": "tiny", "share": 1 / 3, "radius_m": 1e-100,
             "capacity_mbps": 120, "cost": 0.5},
        ],
    }
    base_config["users"]["count"] = {"mode": "fixed", "n": 1}
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps(base_config), encoding="utf-8")
    experiment = tmp_path / "experiment.json"
    experiment.write_text(json.dumps({
        "name": "large_gap", "base_scenario": str(scenario),
        "seeds": {"start": 10, "count": 1}, "sweep": {},
        "algorithms": [{"name": "exact"}, {"name": "greedy"}],
    }), encoding="utf-8")
    real_solve = module.solve_checked

    def expensive_valid_solution(instance, algorithm, params, **kwargs):
        result = real_solve(instance, algorithm, params, **kwargs)
        if algorithm == "exact":
            return result
        big = next(c.id for c in instance.candidates if c.type == "big")
        solution = Solution([c.id for c in instance.candidates],
                            {instance.users[0].id: big})
        report = validate_solution(instance, solution)
        assert report.valid
        return replace(result, solution=solution, validation=report, cost=report.cost,
                       n_active=len(solution.active))

    monkeypatch.setattr(module, "solve_checked", expensive_valid_solution)
    summary = run_experiment(experiment, tmp_path / "out")
    with summary.open(newline="", encoding="utf-8") as stream:
        rows = {r["algorithm"]: r for r in csv.DictReader(stream)}
    assert rows["exact"]["status"] == "optimal"
    assert float(rows["greedy"]["gap_pct"]) == pytest.approx(100.0)


@pytest.mark.parametrize(("name", "row_count", "limit"), [
    ("baseline", 12, 2), ("scale", 24, 0.1), ("density", 24, 0.1),
])
def test_shipped_two_seed_pilots(name, row_count, limit, tmp_path, monkeypatch):
    import matplotlib
    import wapopt.experiments as module

    matplotlib.use("Agg")
    from wapopt.plotting import summarize_results

    experiment = json.loads((ROOT / "configs" / "experiments" / f"{name}.json").read_text(
        encoding="utf-8"))
    experiment["seeds"]["count"] = 2
    experiment["time_limit_s"] = limit
    if "base_scenario" in experiment:
        experiment["base_scenario"] = str(ROOT / experiment["base_scenario"])
    else:
        experiment["base_scenarios"] = [str(ROOT / path)
                                        for path in experiment["base_scenarios"]]
    path = tmp_path / "pilot.json"
    path.write_text(json.dumps(experiment), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == row_count
    for row in rows:
        instance = load_instance(summary.parent / "instances" / f"{row['instance_key']}.json")
        run = json.loads((summary.parent / "runs" /
                          f"{row['instance_key']}-{row['algorithm']}.json").read_text(
                              encoding="utf-8"))
        solution = Solution(**run["solution"]) if run["solution"] is not None else None
        assert run["instance_id"] == instance.instance_id == row["instance_id"]
        assert asdict(validate_solution(instance, solution)) == run["validation"]
        assert str(run["validation"]["valid"]) == row["valid"]
    assert all(p.stat().st_size > 0 for p in summarize_results(summary.parent))
    original = summary.read_bytes()
    monkeypatch.setattr(module, "generate_instance", lambda *_: pytest.fail("regenerated"))
    monkeypatch.setattr(module, "solve_checked", lambda *_: pytest.fail("reran"))
    assert run_experiment(path, tmp_path / "results", resume=True) == summary
    assert summary.read_bytes() == original
    print(f"{name}: {len(rows)} rows; statuses "
          f"{dict(Counter((r['algorithm'], r['status']) for r in rows))}")
