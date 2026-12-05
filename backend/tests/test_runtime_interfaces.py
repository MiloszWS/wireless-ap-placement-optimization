import csv
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from wapopt.config import load_config
from wapopt.experiments import (
    SUMMARY_COLUMNS,
    run_experiment,
    solve_checked,
)
from wapopt.generator import generate_instance
from wapopt.plotting import summarize_results
from wapopt.solution import AlgorithmParams, Solution

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "configs/scenarios/micro_uniform.json"


@pytest.fixture(autouse=True)
def noninteractive_backend():
    import matplotlib
    matplotlib.use("Agg")


def command(*args):
    return subprocess.run([sys.executable, "-m", "wapopt.cli", *map(str, args)],
                          cwd=ROOT, capture_output=True, text=True)


def experiment_file(tmp_path, algorithms=None, sweep=None):
    data = {
        "name": "pilot", "base_scenario": str(SCENARIO),
        "seeds": {"start": 0, "count": 2},
        "sweep": sweep if sweep is not None else {
            "users.distribution.mode": ["uniform", "clustered"],
            "users.count.density_per_100m2": [0.5, 1.2],
        },
        "algorithms": algorithms or [{"name": "exact"}, {"name": "greedy"}],
        "time_limit_s": 5,
    }
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_cli_end_to_end_and_error_codes(tmp_path):
    instance, result, image = (tmp_path / "instance.json", tmp_path / "run.json",
                               tmp_path / "map.png")
    assert command("--help").returncode == 0
    for name in ("generate", "check", "solve", "validate", "plot", "experiment",
                 "summarize"):
        assert command(name, "--help").returncode == 0
    assert command("generate", "--config", SCENARIO, "--seed", 7, "--set",
                   "users.count.density_per_100m2=0.5", "--out", instance).returncode == 0
    assert command("check", "--instance", instance).returncode == 0
    solved = command("solve", "--instance", instance, "--algorithm", "greedy",
                     "--param", "criterion=demand", "--time-limit", "5", "--out", result)
    assert solved.returncode == 0, solved.stderr
    assert command("validate", "--instance", instance, "--solution", result).returncode == 0
    assert command("plot", "--instance", instance, "--solution", result,
                   "--out", image).returncode == 0
    assert image.stat().st_size > 0
    invalid = json.loads(result.read_text(encoding="utf-8"))
    invalid["solution"]["assignment"] = {}
    result.write_text(json.dumps(invalid), encoding="utf-8")
    assert command("validate", "--instance", instance, "--solution", result).returncode == 1
    assert command("plot", "--instance", instance, "--solution", result,
                   "--out", image).returncode == 1
    assert command("solve", "--instance", instance, "--algorithm", "greedy",
                   "--param", "typo=1", "--out", result).returncode == 1
    assert command("solve", "--instance", instance).returncode == 2
    error = command("--debug", "check", "--instance", tmp_path / "missing")
    assert error.returncode == 1 and "Traceback" in error.stderr
    error = command("check", "--instance", tmp_path / "missing")
    assert error.returncode == 1 and "Traceback" not in error.stderr


def test_experiment_sweep_resume_and_certified_gaps(tmp_path, monkeypatch):
    path = experiment_file(tmp_path)
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == [*SUMMARY_COLUMNS,
                                     "sweep_users.count.density_per_100m2",
                                     "sweep_users.distribution.mode"]
        rows = list(reader)
    assert len(rows) == 16
    assert {r["distribution"] for r in rows} == {"uniform", "clustered"}
    assert {r["density_per_100m2"] for r in rows} == {"0.5", "1.2"}
    assert len(list((summary.parent / "instances").glob("*.json"))) == 8
    assert len(list((summary.parent / "runs").glob("*.json"))) == 16
    assert all(r["gap_pct"] != "" for r in rows if r["valid"] == "True")
    before = summary.read_bytes()
    import wapopt.experiments as module
    monkeypatch.setattr(module, "generate_instance", lambda *_: pytest.fail("regenerated"))
    monkeypatch.setattr(module, "solve_checked", lambda *_: pytest.fail("reran"))
    assert run_experiment(path, tmp_path / "results", resume=True) == summary
    assert summary.read_bytes() == before
    assert all(p.is_file() for p in summarize_results(summary.parent))
    run = next((summary.parent / "runs").glob("*.json"))
    data = json.loads(run.read_text(encoding="utf-8"))
    data["validation"]["valid"] = not data["validation"]["valid"]
    run.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="validation"):
        run_experiment(path, tmp_path / "results", resume=True)


def test_no_gap_without_certified_optimum(tmp_path):
    path = experiment_file(tmp_path, algorithms=[{"name": "greedy"}], sweep={})
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(newline="", encoding="utf-8") as stream:
        assert all(not row["gap_pct"] and not row["optimal_cost"]
                   for row in csv.DictReader(stream))


def test_solve_rejects_invalid_algorithm_solution(monkeypatch):
    from wapopt.algorithms import ALGORITHMS

    instance = generate_instance(load_config(SCENARIO))
    valid_result = ALGORITHMS["greedy"](instance, AlgorithmParams(time_limit_s=5))
    bad = replace(valid_result, solution=Solution([], {}), status="feasible")
    monkeypatch.setitem(ALGORITHMS, "greedy", lambda *_: bad)
    with pytest.raises(ValueError, match="invalid solution"):
        solve_checked(instance, "greedy", AlgorithmParams(time_limit_s=5))


def test_plot_cost_uses_common_feasible_instances(tmp_path, monkeypatch):
    import wapopt.plotting as plotting

    path = experiment_file(tmp_path)
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    target = rows[0]["instance_id"]
    for row in rows:
        if row["instance_id"] == target and row["algorithm"] == "greedy":
            row["valid"] = "False"
    with summary.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    calls = []
    monkeypatch.setattr(plotting, "_series",
                        lambda data, x, y, label, path: calls.append((y, data)))
    summarize_results(summary.parent)
    for y, data in calls:
        if y in ("cost", "gap_pct"):
            assert all(row["instance_id"] != target for row in data)
        if y == "runtime_s":
            assert any(row["instance_id"] == target for row in data)


def test_plot_keeps_distinct_sweeps_with_same_instance_id(tmp_path, monkeypatch):
    import wapopt.plotting as plotting

    path = experiment_file(tmp_path)
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    first, second = rows[0]["instance_key"], rows[2]["instance_key"]
    for row in rows:
        if row["instance_key"] == second:
            row["instance_id"] = rows[0]["instance_id"]
        if row["instance_key"] == first and row["algorithm"] == "greedy":
            row["valid"] = "False"
    with summary.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    calls = []
    monkeypatch.setattr(plotting, "_series",
                        lambda data, x, y, label, path: calls.append((y, data)))
    summarize_results(summary.parent)
    cost_rows = next(data for y, data in calls if y == "cost")
    assert all(row["instance_key"] != first for row in cost_rows)
    assert sum(row["instance_key"] == second for row in cost_rows) == 2


def test_notebook_code_and_actions(tmp_path, monkeypatch):
    pytest.importorskip("ipywidgets")
    import matplotlib.pyplot as plt

    notebook = json.loads((ROOT / "notebooks/explorer.ipynb").read_text(encoding="utf-8"))
    namespace = {}
    for cell in notebook["cells"]:
        if cell["cell_type"] == "code":
            exec("".join(cell["source"]), namespace)
    monkeypatch.setitem(namespace, "display", lambda *_: None)
    namespace["generate"](None)
    assert namespace["state"]["instance"] is not None
    namespace["solve"](None)
    assert namespace["state"]["result"].validation.valid
    path = tmp_path / "notebook-instance.json"
    namespace["save_path"].value = str(path)
    namespace["save"](None)
    assert path.is_file()
    namespace["grid_mode"].value = "rows/cols"
    namespace["distribution"].value = "clustered"
    namespace["generate"](None)
    assert len(namespace["state"]["instance"].candidates) == 6
    assert namespace["state"]["instance"].metadata["config"]["users"]["distribution"][
        "mode"] == "clustered"
    plt.close("all")


def test_summarize_accepts_specification_columns(tmp_path):
    path = experiment_file(tmp_path, algorithms=[{"name": "greedy"}], sweep={})
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    with summary.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=SUMMARY_COLUMNS[:-2],
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    assert len(summarize_results(summary.parent)) == 5


def test_invalid_experiment_time_limit_rejected(tmp_path):
    path = experiment_file(tmp_path, algorithms=[
        {"name": "greedy", "params": {"time_limit_s": 1}}
    ], sweep={})
    data = json.loads(path.read_text(encoding="utf-8"))
    data["time_limit_s"] = -1
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="time_limit_s"):
        run_experiment(path, tmp_path / "results")
