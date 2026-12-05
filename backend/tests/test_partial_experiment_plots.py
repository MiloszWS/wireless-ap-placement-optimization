import csv
import json
from pathlib import Path

import matplotlib
import pytest

matplotlib.use("Agg")

from wapopt.experiments import run_experiment
from wapopt import plotting


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def experiment_summary(tmp_path):
    config = {
        "name": "partial",
        "base_scenario": str(ROOT / "configs/scenarios/micro_uniform.json"),
        "seeds": {"start": 0, "count": 2},
        "algorithms": [{"name": "greedy"}, {"name": "exact"}],
        "time_limit_s": 5,
    }
    path = tmp_path / "input.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    with summary.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 4 and all(row["valid"] == "True" for row in rows)
    return summary, rows


def write_rows(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def observe_plots(monkeypatch, results):
    series, bars, figures = [], [], {}
    original_series = plotting._series
    original_barh = plotting.plt.Axes.barh
    original_savefig = plotting.Figure.savefig

    def record_series(rows, x, y, label, path):
        series.append((x, y, list(rows)))
        return original_series(rows, x, y, label, path)

    def record_barh(ax, names, rates, *args, **kwargs):
        bars.extend(zip(names, rates))
        return original_barh(ax, names, rates, *args, **kwargs)

    def record_savefig(fig, path, *args, **kwargs):
        ax = fig.axes[0]
        figures[path.name] = (ax.get_xlabel(), [text.get_text() for text in ax.texts])
        return original_savefig(fig, path, *args, **kwargs)

    monkeypatch.setattr(plotting, "_series", record_series)
    monkeypatch.setattr(plotting.plt.Axes, "barh", record_barh)
    monkeypatch.setattr(plotting.Figure, "savefig", record_savefig)
    paths = plotting.summarize_results(results)
    assert all(path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n") for path in paths)
    return series, bars, figures


def test_partial_results_require_missing_algorithm(experiment_summary, monkeypatch):
    summary, rows = experiment_summary
    greedy = [row for row in rows if row["algorithm"] == "greedy"]
    write_rows(summary, greedy)

    series, bars, figures = observe_plots(monkeypatch, summary.parent)

    assert all(not data for _, y, data in series if y in {"cost", "gap_pct"})
    assert len(next(data for _, y, data in series if y == "runtime_s")) == 2
    assert all(figures[name][1] for name in
               ("cost_vs_n.png", "cost_vs_density.png", "gap_vs_n.png"))
    assert len(bars) == 1 and bars[0][1] == 0
    assert "greedy" in bars[0][0] and "exact" not in bars[0][0]
    assert "n=2 runs" in bars[0][0]
    assert "observed" in figures["failure_rate.png"][0].lower()


def test_complete_results_use_only_common_valid_instances(experiment_summary, monkeypatch):
    summary, rows = experiment_summary
    excluded = rows[0]["instance_key"]
    next(row for row in rows
         if row["instance_key"] == excluded and row["algorithm"] == "exact")["valid"] = "False"
    write_rows(summary, rows)

    series, bars, _ = observe_plots(monkeypatch, summary.parent)

    for _, y, data in series:
        if y in {"cost", "gap_pct"}:
            assert len(data) == 2
            assert {row["algorithm"] for row in data} == {"greedy", "exact"}
            assert all(row["instance_key"] != excluded for row in data)
        else:
            assert len(data) == 4
    assert sorted(rate for _, rate in bars) == [0, 0.5]


def test_missing_run_excludes_only_its_instance(experiment_summary, monkeypatch):
    summary, rows = experiment_summary
    missing_key = rows[0]["instance_key"]
    write_rows(summary, [row for row in rows
                         if not (row["instance_key"] == missing_key
                                 and row["algorithm"] == "exact")])

    series, bars, _ = observe_plots(monkeypatch, summary.parent)

    for _, y, data in series:
        if y in {"cost", "gap_pct"}:
            assert len(data) == 2
            assert {row["algorithm"] for row in data} == {"greedy", "exact"}
            assert all(row["instance_key"] != missing_key for row in data)
        else:
            assert len(data) == 3
    assert sorted(rate for _, rate in bars) == [0, 0]
    assert sorted(" ".join(label.split()).split("|")[-1].strip()
                  for label, _ in bars) == ["n=1 runs", "n=2 runs"]


def test_standalone_csv_keeps_observed_algorithms(experiment_summary, tmp_path, monkeypatch):
    _, rows = experiment_summary
    standalone = tmp_path / "standalone"
    standalone.mkdir()
    write_rows(standalone / "summary.csv", [row for row in rows
                                             if row["algorithm"] == "greedy"])
    series, _, _ = observe_plots(monkeypatch, standalone)
    assert all(len(data) == 2 for _, y, data in series if y in {"cost", "gap_pct"})


@pytest.mark.parametrize("algorithms", [None, [], [{"name": "greedy"}, {"name": "greedy"}],
                                          [{"name": "unknown"}], [{"name": "greedy",
                                                                    "params": {"typo": 1}}]])
def test_invalid_algorithm_declarations_are_not_silently_ignored(
        experiment_summary, algorithms):
    summary, _ = experiment_summary
    path = summary.parent / "experiment.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["algorithms"] = algorithms
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError, match="algorithms"):
        plotting.summarize_results(summary.parent)


def test_summary_rejects_unconfigured_algorithm(experiment_summary):
    summary, _ = experiment_summary
    path = summary.parent / "experiment.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["algorithms"] = [{"name": "greedy"}]
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError, match="algorithm not in experiment.json"):
        plotting.summarize_results(summary.parent)


def test_plots_do_not_require_original_scenario_file(experiment_summary):
    summary, _ = experiment_summary
    path = summary.parent / "experiment.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["base_scenario"] = "no-longer-available.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    assert len(plotting.summarize_results(summary.parent)) == 5
