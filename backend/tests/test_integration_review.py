import csv
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from wapopt.config import load_config
from wapopt.experiments import run_experiment
from wapopt.generator import generate_instance
from wapopt.instance import save_instance
from wapopt.solution import AlgorithmParams, save_run_result

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "configs/scenarios/micro_uniform.json"


def experiment(tmp_path, *, sweep=None, count=2):
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps({
        "name": "review", "base_scenario": str(SCENARIO),
        "seeds": {"start": 0, "count": count},
        "sweep": sweep or {},
        "algorithms": [{"name": "exact", "params": {"max_candidates": 5}},
                       {"name": "greedy"}],
    }), encoding="utf-8")
    return path


def test_error_results_continue_and_resume(tmp_path, monkeypatch):
    import wapopt.experiments as module

    path = experiment(tmp_path)
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["status"] for row in rows if row["algorithm"] == "exact"] == [
        "error", "error"]
    assert len(rows) == 4
    for run in (summary.parent / "runs").glob("*-exact.json"):
        result = json.loads(run.read_text(encoding="utf-8"))
        assert result["validation"]["valid"] is False
        assert "max_candidates" in result["stats"]["error"]
    monkeypatch.setattr(module, "solve_checked", lambda *_: pytest.fail("reran"))
    assert run_experiment(path, tmp_path / "results", resume=True) == summary


def test_error_status_does_not_hide_invalid_solution(monkeypatch):
    from wapopt.algorithms import ALGORITHMS
    from wapopt.experiments import solve_checked
    from wapopt.solution import Solution

    instance = generate_instance(load_config(SCENARIO))
    params = AlgorithmParams()
    result = ALGORITHMS["greedy"](instance, params)
    result = replace(result, status="error", solution=Solution([], {}))
    monkeypatch.setitem(ALGORITHMS, "greedy", lambda *_: result)
    with pytest.raises(ValueError, match="invalid solution"):
        solve_checked(instance, "greedy", params)


def test_cli_saves_error_result_and_returns_failure(tmp_path):
    from wapopt.cli import main

    instance = tmp_path / "instance.json"
    output = tmp_path / "result.json"
    save_instance(generate_instance(load_config(SCENARIO)), instance)
    assert main(["solve", "--instance", str(instance), "--algorithm", "exact",
                 "--param", "max_candidates=5", "--out", str(output)]) == 1
    assert json.loads(output.read_text(encoding="utf-8"))["status"] == "error"


def test_resume_changes_with_environment_and_validates_metadata(tmp_path, monkeypatch):
    import wapopt.experiments as module

    path = experiment(tmp_path, count=1)
    # Avoid the solver error so this test isolates resume behavior.
    data = json.loads(path.read_text(encoding="utf-8"))
    data["algorithms"] = [{"name": "greedy"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    first = run_experiment(path, tmp_path / "results")
    old = module._environment()
    monkeypatch.setattr(module, "_environment", lambda: {**old, "implementation": "changed"})
    second = run_experiment(path, tmp_path / "results", resume=True)
    assert second != first
    environment = second.parent / "environment.json"
    data = json.loads(environment.read_text(encoding="utf-8"))
    data["numpy"] = "tampered"
    environment.write_text(json.dumps(data), encoding="utf-8")
    before = environment.read_bytes()
    with pytest.raises(ValueError, match="environment"):
        run_experiment(path, tmp_path / "results", resume=True)
    assert environment.read_bytes() == before


def test_fingerprint_tracks_source_and_dependency_versions(monkeypatch):
    import wapopt.experiments as module

    before = module._environment()
    read_bytes = Path.read_bytes

    def modified(path):
        data = read_bytes(path)
        return data + b"changed" if path.name == "greedy.py" else data

    monkeypatch.setattr(Path, "read_bytes", modified)
    assert module._environment()["implementation"] != before["implementation"]
    monkeypatch.setattr(module.importlib.metadata, "version", lambda _: "changed")
    assert module._environment()["scipy"] != before["scipy"]


def test_fresh_runs_never_reuse_timestamp(tmp_path, monkeypatch):
    import wapopt.experiments as module

    class FixedDatetime:
        @staticmethod
        def now():
            return module_real_datetime(2026, 1, 1).astimezone()

    module_real_datetime = module.datetime
    monkeypatch.setattr(module, "datetime", FixedDatetime)
    path = experiment(tmp_path, count=1)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["algorithms"] = [{"name": "greedy"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    first = run_experiment(path, tmp_path / "results")
    contents = first.read_bytes()
    second = run_experiment(path, tmp_path / "results")
    assert first != second
    assert first.read_bytes() == contents


@pytest.mark.parametrize("kind", ["instance", "run"])
def test_artifact_write_failure_preserves_existing_file(tmp_path, monkeypatch, kind):
    import wapopt.algorithms as algorithms

    instance = generate_instance(load_config(SCENARIO))
    target = tmp_path / "artifact.json"
    target.write_text("original", encoding="utf-8")
    sentinel = tmp_path / "unrelated.tmp"
    sentinel.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(OSError("failed")))
    with pytest.raises(OSError, match="failed"):
        if kind == "instance":
            save_instance(instance, target)
        else:
            result = algorithms.ALGORITHMS["greedy"](instance, AlgorithmParams())
            save_run_result(result, target)
    assert target.read_text(encoding="utf-8") == "original"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["artifact.json", "unrelated.tmp"]


@pytest.mark.parametrize("exception", [OSError, KeyboardInterrupt])
def test_interrupted_partial_text_write_preserves_previous_file(tmp_path, exception):
    from wapopt._io import atomic_text_write

    target = tmp_path / "artifact.json"
    target.write_text("original", encoding="utf-8")

    def partial(stream):
        stream.write('{"partial":')
        raise exception("interrupted")

    with pytest.raises(exception, match="interrupted"):
        atomic_text_write(target, partial)
    assert target.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("kind", ["instances", "runs"])
def test_interrupted_experiment_can_resume(tmp_path, monkeypatch, kind):
    path = experiment(tmp_path, count=1)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["algorithms"] = [{"name": "greedy"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    replace_file = os.replace

    def interrupt(source, target):
        if Path(target).parent.name == kind:
            raise OSError("interrupted")
        replace_file(source, target)

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        run_experiment(path, tmp_path / "results")
    directory = next((tmp_path / "results" / "review").iterdir())
    assert not list((directory / kind).glob("*.json"))
    assert not list(directory.rglob("*.tmp"))
    stale = directory / kind / ".interrupted.tmp"
    stale.write_text("{", encoding="utf-8")
    monkeypatch.setattr(os, "replace", replace_file)
    assert run_experiment(path, tmp_path / "results", resume=True).parent == directory
    assert stale.read_text(encoding="utf-8") == "{"


def test_preexisting_corrupt_artifact_is_reported_not_deleted(tmp_path):
    path = experiment(tmp_path, count=1)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["algorithms"] = [{"name": "greedy"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    run = next((summary.parent / "runs").glob("*.json"))
    run.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON"):
        run_experiment(path, tmp_path / "results", resume=True)
    assert run.read_text(encoding="utf-8") == "{"


def test_cli_rejects_resolved_alias(tmp_path):
    from wapopt.cli import main

    instance = tmp_path / "instance.json"
    save_instance(generate_instance(load_config(SCENARIO)), instance)
    before = instance.read_bytes()
    assert main(["solve", "--instance", str(instance), "--algorithm", "greedy",
                 "--out", str(tmp_path / "." / "instance.json")]) == 1
    assert instance.read_bytes() == before


def test_cli_rejects_config_candidate_hardlink_and_plot_aliases(tmp_path):
    from wapopt.cli import main

    config = tmp_path / "scenario.json"
    data = json.loads(SCENARIO.read_text(encoding="utf-8"))
    data["candidates"]["placement"] = {"mode": "file", "path": "sites.csv"}
    config.write_text(json.dumps(data), encoding="utf-8")
    sites = tmp_path / "sites.csv"
    sites.write_text("id,x_m,y_m\nsite,1,1\n", encoding="utf-8")
    for output, source in ((config, config), (sites, sites)):
        before = source.read_bytes()
        assert main(["generate", "--config", str(config), "--out", str(output)]) == 1
        assert source.read_bytes() == before
    instance = tmp_path / "instance.json"
    save_instance(generate_instance(load_config(config)), instance)
    alias = tmp_path / "hardlink.json"
    os.link(instance, alias)
    before = instance.read_bytes()
    assert main(["solve", "--instance", str(instance), "--algorithm", "greedy",
                 "--out", str(alias)]) == 1
    assert instance.read_bytes() == before
    solution = tmp_path / "solution.json"
    solution.write_text("{}", encoding="utf-8")
    for source in (instance, solution):
        before = source.read_bytes()
        assert main(["plot", "--instance", str(instance), "--solution", str(solution),
                     "--out", str(source)]) == 1
        assert source.read_bytes() == before


def test_plot_groups_include_distribution_and_other_sweeps(tmp_path, monkeypatch):
    import matplotlib
    matplotlib.use("Agg")
    import wapopt.plotting as plotting

    path = experiment(tmp_path, count=1, sweep={
        "users.distribution.mode": ["uniform", "clustered"],
        "candidates.radius_m": [18, 30],
    })
    data = json.loads(path.read_text(encoding="utf-8"))
    data["algorithms"] = [{"name": "greedy"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
        fields = rows[0].keys()
    rows[0]["valid"] = "False"
    with summary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    labels, bars = [], []
    original = plotting.plt.Axes.plot
    original_barh = plotting.plt.Axes.barh

    def record(ax, *args, **kwargs):
        labels.append(kwargs.get("label"))
        return original(ax, *args, **kwargs)

    def record_barh(ax, names, rates, *args, **kwargs):
        bars.extend(zip(names, rates))
        return original_barh(ax, names, rates, *args, **kwargs)

    monkeypatch.setattr(plotting.plt.Axes, "plot", record)
    monkeypatch.setattr(plotting.plt.Axes, "barh", record_barh)
    plotting.summarize_results(summary.parent)
    cost_labels = [label for label in labels if label and label.startswith("greedy")]
    assert any("uniform" in label for label in cost_labels)
    assert any("clustered" in label for label in cost_labels)
    assert any("candidates.radius_m=18" in label for label in cost_labels)
    assert any("candidates.radius_m=30" in label for label in cost_labels)
    assert len(bars) == 4
    assert sorted(rate for _, rate in bars) == [0, 0, 0, 1]
    assert all(any(mode in label for label, _ in bars) for mode in ("uniform", "clustered"))
    assert all(any(f"candidates.radius_m={radius}" in label.replace("\n", " ")
                   for label, _ in bars) for radius in (18, 30))


def test_summarize_rejects_input_alias(tmp_path):
    import matplotlib
    matplotlib.use("Agg")
    from wapopt.plotting import summarize_results

    path = experiment(tmp_path, count=1)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["algorithms"] = [{"name": "greedy"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    out = tmp_path / "plots"
    out.mkdir()
    os.link(summary, out / "cost_vs_n.png")
    before = summary.read_bytes()
    with pytest.raises(ValueError, match="aliases"):
        summarize_results(summary.parent, out)
    assert summary.read_bytes() == before


def test_plot_count_object_and_indexed_sweeps(tmp_path):
    import matplotlib
    matplotlib.use("Agg")
    from wapopt.plotting import _conditions, _group, _read_summary

    scenario = tmp_path / "scenario.json"
    data = json.loads(SCENARIO.read_text(encoding="utf-8"))
    data["users"]["distribution"] = {
        "mode": "clustered", "centers": [[5, 5], [10, 10], [15, 15]],
    }
    scenario.write_text(json.dumps(data), encoding="utf-8")
    path = experiment(tmp_path, count=1, sweep={
        "users.count": [{"mode": "fixed", "n": 10}, {"mode": "fixed", "n": 20}],
        "users.distribution.centers.0.0": [5, 6],
    })
    data = json.loads(path.read_text(encoding="utf-8"))
    data["base_scenario"] = str(scenario)
    data["algorithms"] = [{"name": "greedy"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    rows = _read_summary(summary)
    _conditions(rows, summary.parent)
    groups = {_group(row) for row in rows}
    assert len(groups) == 2
    assert sorted(row["n"] for row in rows) == [10, 10, 20, 20]


def test_standalone_summary_separates_known_candidate_counts(tmp_path):
    from wapopt.plotting import _conditions, _group

    rows = [
        {"algorithm": "greedy", "scenario": "micro", "distribution": "uniform",
         "m": "6"},
        {"algorithm": "greedy", "scenario": "micro", "distribution": "uniform",
         "m": "12"},
    ]
    _conditions(rows, tmp_path)
    assert _group(rows[0]) != _group(rows[1])


@pytest.mark.parametrize("scenario_name", ["=1+2", "+2", "-2", "@x", " \t=1", "\tvalue"])
def test_spreadsheet_export_preserves_original(tmp_path, scenario_name):
    scenario = tmp_path / "scenario.json"
    data = json.loads(SCENARIO.read_text(encoding="utf-8"))
    data["scenario"] = scenario_name
    scenario.write_text(json.dumps(data), encoding="utf-8")
    path = experiment(tmp_path, count=1)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["base_scenario"] = str(scenario)
    data["algorithms"] = [{"name": "greedy"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(encoding="utf-8", newline="") as stream:
        original = next(csv.DictReader(stream))
    with (summary.parent / "summary_spreadsheet.csv").open(
            encoding="utf-8", newline="") as stream:
        safe = next(csv.DictReader(stream))
    assert original["scenario"] == scenario_name
    assert safe["scenario"] == "'" + scenario_name
    assert safe["n"] == original["n"]
