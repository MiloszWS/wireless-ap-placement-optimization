import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest

from wapopt.algorithms import ALGORITHMS
from wapopt.config import ConfigError
from wapopt.experiments import run_experiment

ROOT = Path(__file__).resolve().parents[1]


def experiment(tmp_path, base_config, **changes):
    base_config["users"]["count"] = {"mode": "fixed", "n": 2}
    base_config["candidates"] = {
        "placement": {"mode": "grid", "rows": 1, "cols": 2},
        "radius_m": 1000, "capacity_mbps": 1000, "cost": 1,
    }
    data = {
        "name": "gui", "base_scenario": base_config,
        "seeds": {"start": 0, "count": 1}, "sweep": {},
        "algorithms": [{"name": "greedy"}, {"name": "exact"}],
        "time_limit_s": None,
    }
    data.update(changes)
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def read_rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def command(*args):
    return subprocess.run([sys.executable, "-m", "wapopt.cli", *map(str, args)],
                          cwd=ROOT, capture_output=True, text=True)


def test_jsonl_contract_and_explicit_resume(tmp_path, base_config):
    path = experiment(tmp_path, base_config)
    result = command("experiment", "--config", path, "--out", tmp_path / "out",
                     "--progress", "jsonl")
    assert result.returncode == 0, result.stderr
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert [event["event"] for event in events] == [
        "started", "instance_generated", "run_started", "run_finished",
        "run_started", "run_finished", "finished",
    ]
    assert [set(event) for event in events] == [
        {"event", "experiment_dir", "total_runs", "total_instances"},
        {"event", "index", "instance_id", "n", "m"},
        {"event", "index", "instance_id", "algorithm"},
        {"event", "index", "instance_id", "algorithm", "status", "valid", "cost",
         "runtime_s"},
        {"event", "index", "instance_id", "algorithm"},
        {"event", "index", "instance_id", "algorithm", "status", "valid", "cost",
         "runtime_s"},
        {"event", "summary_csv", "completed_runs"},
    ]
    directory = Path(events[0]["experiment_dir"])
    assert events[0]["total_runs"] == 2 and events[0]["total_instances"] == 1
    assert events[-1]["completed_runs"] == 2
    assert Path(events[-1]["summary_csv"]) == directory / "summary.csv"
    status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
    assert status["status"] == "finished"
    assert status["completed_runs"] == status["total_runs"] == 2
    assert status["started_at"] and status["finished_at"]
    result = command("experiment", "--config", path, "--out", tmp_path / "elsewhere",
                     "--resume-dir", directory, "--progress", "jsonl")
    assert result.returncode == 0, result.stderr
    resumed = [json.loads(line) for line in result.stdout.splitlines()]
    assert [e["event"] for e in resumed] == [
        "started", "instance_generated", "run_finished", "run_finished", "finished"]
    assert all(e["skipped"] is True for e in resumed if e["event"] == "run_finished")
    assert len(read_rows(directory / "summary.csv")) == 2


def test_jsonl_and_partial_csv_are_visible_while_process_runs(tmp_path, base_config):
    path = experiment(tmp_path, base_config)
    script = (
        "import sys, time\n"
        "from wapopt.algorithms import ALGORITHMS\n"
        "from wapopt.cli import main\n"
        "original = ALGORITHMS['exact']\n"
        "def delayed(instance, params):\n"
        "    time.sleep(2)\n"
        "    return original(instance, params)\n"
        "ALGORITHMS['exact'] = delayed\n"
        "sys.exit(main(sys.argv[1:]))\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, "experiment", "--config", str(path),
         "--out", str(tmp_path / "out"), "--progress", "jsonl"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        events = []
        while not events or events[-1]["event"] != "run_finished":
            line = process.stdout.readline()
            assert line, process.stderr.read()
            events.append(json.loads(line))
        directory = Path(events[0]["experiment_dir"])
        assert process.poll() is None
        rows = read_rows(directory / "summary.csv")
        assert len(rows) == 1 and rows[0]["algorithm"] == "greedy"
        assert len(list((directory / "runs").glob("*.json"))) == 1
        remaining, stderr = process.communicate(timeout=20)
        assert process.returncode == 0, stderr
        assert json.loads(remaining.splitlines()[-1])["event"] == "finished"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_jsonl_failure_and_resume_identity(tmp_path, base_config):
    path = experiment(tmp_path, base_config)
    out = tmp_path / "out"
    summary = run_experiment(path, out)
    before = {p.name: p.read_bytes() for p in summary.parent.iterdir() if p.is_file()}
    config = json.loads(path.read_text(encoding="utf-8"))
    config["seeds"]["start"] = 4
    path.write_text(json.dumps(config), encoding="utf-8")
    result = command("experiment", "--config", path, "--resume-dir", summary.parent,
                     "--progress", "jsonl")
    assert result.returncode == 1
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(events) == 1 and events[0]["event"] == "failed"
    assert "identity" in events[0]["message"]
    assert before == {p.name: p.read_bytes() for p in summary.parent.iterdir() if p.is_file()}


def test_jsonl_reports_argument_errors():
    result = command("experiment", "--progress", "jsonl")
    assert result.returncode == 2 and result.stderr
    assert json.loads(result.stdout)["event"] == "failed"


def test_process_interruption_and_resume_without_duplicates(tmp_path, base_config):
    path = experiment(tmp_path, base_config)
    script = (
        "import os, sys\n"
        "from wapopt.algorithms import ALGORITHMS\n"
        "from wapopt.cli import main\n"
        "def interrupted(instance, params):\n"
        "    os._exit(75)\n"
        "ALGORITHMS['exact'] = interrupted\n"
        "sys.exit(main(sys.argv[1:]))\n"
    )
    process = subprocess.run(
        [sys.executable, "-c", script, "experiment", "--config", str(path),
         "--out", str(tmp_path / "out"), "--progress", "jsonl"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert process.returncode == 75
    events = [json.loads(line) for line in process.stdout.splitlines()]
    directory = Path(events[0]["experiment_dir"])
    assert events[-1]["event"] == "run_started"
    assert len(read_rows(directory / "summary.csv")) == 1
    assert json.loads((directory / "status.json").read_text(
        encoding="utf-8"))["status"] == "running"
    resumed = command("experiment", "--config", path, "--resume-dir", directory,
                      "--progress", "jsonl")
    assert resumed.returncode == 0, resumed.stderr
    events = [json.loads(line) for line in resumed.stdout.splitlines()]
    assert [event.get("skipped", False) for event in events
            if event["event"] == "run_finished"] == [True, False]
    rows = read_rows(directory / "summary.csv")
    assert len(rows) == len({row["run_id"] for row in rows}) == 2


def test_incremental_interrupt_resume_and_gap_repair(tmp_path, base_config):
    path = experiment(tmp_path, base_config)
    directory = None

    def interrupt(event):
        nonlocal directory
        if event["event"] == "started":
            directory = Path(event["experiment_dir"])
        if event["event"] == "run_finished":
            rows = read_rows(directory / "summary.csv")
            assert len(rows) == 1 and rows[0]["algorithm"] == "greedy"
            assert not rows[0]["optimal_cost"]
            run = directory / "runs" / f"{rows[0]['instance_key']}-greedy.json"
            assert json.loads(run.read_text(encoding="utf-8"))["stats"]["run_id"] == rows[0]["run_id"]
            status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
            assert status["status"] == "running" and status["completed_runs"] == 1
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_experiment(path, tmp_path / "out", progress=interrupt)
    (directory / "summary.csv").write_text("interrupted partial write", encoding="utf-8")
    events = []
    summary = run_experiment(path, tmp_path / "out", resume_dir=directory,
                             progress=events.append)
    rows = read_rows(summary)
    assert len(rows) == len({row["run_id"] for row in rows}) == 2
    assert all(row["optimal_cost"] == "1" and row["gap_pct"] == "0.0" for row in rows)
    assert [e.get("skipped", False) for e in events if e["event"] == "run_finished"] == [
        True, False]
    assert read_rows(directory / "summary_spreadsheet.csv") == rows
    # A missing summary row or stale gap is repaired from verified run JSON on resume.
    summary.write_text("run_id\nbogus\n", encoding="utf-8")
    run_experiment(path, tmp_path / "out", resume_dir=directory)
    assert read_rows(summary) == rows


def test_gap_is_updated_before_exact_event(tmp_path, base_config):
    path = experiment(tmp_path, base_config)
    directory = None

    def inspect(event):
        nonlocal directory
        if event["event"] == "started":
            directory = Path(event["experiment_dir"])
        if event["event"] == "run_finished" and event["algorithm"] == "exact":
            rows = read_rows(directory / "summary.csv")
            assert len(rows) == 2
            assert all(row["optimal_cost"] == "1" and row["gap_pct"] == "0.0"
                       for row in rows)

    run_experiment(path, tmp_path / "out", progress=inspect)


def test_resume_repairs_gap_after_run_json_before_csv(tmp_path, base_config, monkeypatch):
    import wapopt.experiments as module

    path = experiment(tmp_path, base_config)
    save = module.save_run_result

    def interrupt_after_save(result, target):
        save(result, target)
        if result.algorithm == "exact":
            raise RuntimeError("interrupted after run JSON")

    monkeypatch.setattr(module, "save_run_result", interrupt_after_save)
    with pytest.raises(RuntimeError, match="interrupted after run JSON"):
        run_experiment(path, tmp_path / "out")
    directory = next((tmp_path / "out" / "gui").iterdir())
    assert len(list((directory / "runs").glob("*.json"))) == 2
    assert len(read_rows(directory / "summary.csv")) == 1
    monkeypatch.setattr(module, "save_run_result", save)
    events = []
    summary = run_experiment(path, tmp_path / "out", resume_dir=directory,
                             progress=events.append)
    assert all(row["optimal_cost"] == "1" and row["gap_pct"] == "0.0"
               for row in read_rows(summary))
    assert all(e["skipped"] for e in events if e["event"] == "run_finished")


def test_embedded_nested_sweeps_and_area_format(tmp_path, base_config):
    path = experiment(tmp_path, base_config, sweep={
        "area": [{"width_m": 30, "height_m": 20}, {"width_m": 50, "height_m": 40}],
        "users": [{"count": {"n": 3}}],
    })
    summary = run_experiment(path, tmp_path / "out")
    rows = read_rows(summary)
    assert {row["sweep_area"] for row in rows} == {"30x20", "50x40"}
    assert {row["sweep_users"] for row in rows} == {'{"count":{"n":3}}'}
    assert all(row["n"] == "3" for row in rows)
    for file in (summary.parent / "instances").glob("*.json"):
        config = json.loads(file.read_text(encoding="utf-8"))["metadata"]["config"]
        assert config["users"]["count"] == {"mode": "fixed", "n": 3}
        assert config["users"]["distribution"]["mode"] == "uniform"


def test_embedded_scenario_file_source_is_relative_to_config(tmp_path, base_config):
    path = experiment(tmp_path, base_config)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["base_scenario"]["candidates"]["placement"] = {
        "mode": "file", "path": "candidates.csv"}
    path.write_text(json.dumps(data), encoding="utf-8")
    source = tmp_path / "candidates.csv"
    source.write_text("id,x_m,y_m\nap,5,5\n", encoding="utf-8")
    summary = run_experiment(path, tmp_path / "out")
    assert len(read_rows(summary)) == 2
    conditions = json.loads((summary.parent / "conditions.json").read_text(encoding="utf-8"))
    assert all(conditions.values())
    source.write_text("id,x_m,y_m\nap,6,6\n", encoding="utf-8")
    with pytest.raises(ValueError, match="identity"):
        run_experiment(path, tmp_path / "out", resume_dir=summary.parent)


@pytest.mark.parametrize("limit", [None, 0, 0.1])
def test_common_timeout_propagated(tmp_path, base_config, monkeypatch, limit):
    seen = []
    for name in ("greedy", "exact"):
        solve = ALGORITHMS[name]

        def capture(instance, params, solve=solve):
            seen.append(params.time_limit_s)
            return solve(instance, params)

        monkeypatch.setitem(ALGORITHMS, name, capture)
    path = experiment(tmp_path, base_config, time_limit_s=limit)
    run_experiment(path, tmp_path / "out")
    assert seen == [limit, limit]


@pytest.mark.parametrize("global_limit, individual", [
    (5, [5, 6]), (None, [None, 3]),
])
def test_conflicting_timeouts_are_rejected(tmp_path, base_config, global_limit, individual):
    path = experiment(tmp_path, base_config, time_limit_s=global_limit, algorithms=[
        {"name": "greedy", "params": {"time_limit_s": individual[0]}},
        {"name": "exact", "params": {"time_limit_s": individual[1]}},
    ])
    with pytest.raises(ConfigError, match="time_limit_s"):
        run_experiment(path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_legacy_individual_limits_are_not_silently_changed(tmp_path, base_config):
    path = experiment(tmp_path, base_config, algorithms=[
        {"name": "greedy", "params": {"time_limit_s": 0.1}},
        {"name": "exact", "params": {"time_limit_s": 0.1}},
    ])
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["time_limit_s"]
    path.write_text(json.dumps(data), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "out")
    assert {row["time_limit_s"] for row in read_rows(summary)} == {"0.1"}
    data["algorithms"][1]["params"]["time_limit_s"] = 1
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ConfigError, match="time_limit_s"):
        run_experiment(path, tmp_path / "out")


def test_algorithm_failure_marks_status_failed(tmp_path, base_config, monkeypatch):
    import wapopt.experiments as module

    path = experiment(tmp_path, base_config)
    monkeypatch.setattr(module, "generate_instance",
                        lambda _: (_ for _ in ()).throw(ValueError("generation failed")))
    with pytest.raises(ValueError, match="generation failed"):
        run_experiment(path, tmp_path / "out")
    directory = next((tmp_path / "out" / "gui").iterdir())
    status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
    assert status["status"] == "failed" and status["finished_at"]


def test_atomic_write_retries_transient_windows_locks(tmp_path, monkeypatch):
    import wapopt._io as io

    class Locked(PermissionError):
        winerror = 32

    original = io.os.replace
    attempts = []

    def replace(source, target):
        attempts.append(1)
        if len(attempts) < 3:
            raise Locked("temporarily locked")
        original(source, target)

    monkeypatch.setattr(io.os, "replace", replace)
    monkeypatch.setattr(io.time, "sleep", lambda _: None)
    target = tmp_path / "status.json"
    target.write_text("before", encoding="utf-8")
    io.atomic_text_write(target, lambda stream: stream.write("after"))
    assert len(attempts) == 3 and target.read_text(encoding="utf-8") == "after"
