import csv
import json
import logging
import os
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from wapopt.algorithms import ALGORITHMS
from wapopt.config import load_config
from wapopt.experiments import run_experiment
from wapopt.generator import generate_instance
from wapopt.instance import save_instance
from wapopt.solution import AlgorithmParams, save_run_result

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "configs/scenarios/micro_uniform.json"


def write_experiment(path, bases, algorithms=("exact", "greedy"), count=1):
    path.write_text(json.dumps({
        "name": "final_review", "base_scenarios": [str(p) for p in bases],
        "seeds": {"start": 0, "count": count}, "sweep": {},
        "algorithms": [{"name": name} for name in algorithms],
    }), encoding="utf-8")
    return path


@pytest.mark.parametrize("target", ["instance", "solution"])
def test_extensionless_plot_never_clobbers_inputs(tmp_path, target):
    from wapopt.cli import main

    instance = tmp_path / ("instance.png" if target == "instance" else "instance.json")
    solution = tmp_path / ("solution.png" if target == "solution" else "solution.json")
    obj = generate_instance(load_config(SCENARIO))
    save_instance(obj, instance)
    save_run_result(ALGORITHMS["greedy"](obj, AlgorithmParams()), solution)
    before = instance.read_bytes(), solution.read_bytes()
    output = (instance if target == "instance" else solution).with_suffix("")
    assert main(["plot", "--instance", str(instance), "--solution", str(solution),
                 "--out", str(output)]) == 0
    assert (instance.read_bytes(), solution.read_bytes()) == before
    assert output.read_bytes().startswith(b"\x89PNG")


def test_algorithm_exception_is_recorded_and_batch_continues(tmp_path, monkeypatch, caplog):
    def broken(*_):
        raise RuntimeError("algorithm exploded")

    monkeypatch.setitem(ALGORITHMS, "exact", broken)
    path = write_experiment(tmp_path / "experiment.json", [SCENARIO])
    with caplog.at_level(logging.ERROR):
        summary = run_experiment(path, tmp_path / "results")
    with summary.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["status"] for row in rows] == ["error", "feasible"]
    result = json.loads(next((summary.parent / "runs").glob("*-exact.json")
                             ).read_text(encoding="utf-8"))
    assert not result["validation"]["valid"]
    assert "algorithm exploded" in result["stats"]["error"]
    assert "RuntimeError: algorithm exploded" in result["stats"]["traceback"]
    assert "algorithm exploded" in caplog.text
    assert run_experiment(path, tmp_path / "results", resume=True) == summary


@pytest.mark.parametrize("debug", [False, True])
def test_algorithm_failure_log_obeys_debug(tmp_path, monkeypatch, caplog, debug):
    def broken(*_):
        raise RuntimeError("algorithm exploded")

    monkeypatch.setitem(ALGORITHMS, "exact", broken)
    path = write_experiment(tmp_path / "experiment.json", [SCENARIO])
    with caplog.at_level(logging.ERROR):
        run_experiment(path, tmp_path / "results", debug=debug)
    record = next(record for record in caplog.records if "algorithm exploded" in record.message)
    assert bool(record.exc_info) is debug


def test_validation_errors_are_not_isolated(tmp_path, monkeypatch):
    from dataclasses import replace

    real = ALGORITHMS["exact"]
    monkeypatch.setitem(ALGORITHMS, "exact",
                        lambda instance, params: replace(real(instance, params),
                                                         instance_id="wrong"))
    path = write_experiment(tmp_path / "experiment.json", [SCENARIO])
    with pytest.raises(ValueError, match="inconsistent run identity"):
        run_experiment(path, tmp_path / "results")


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_algorithm_interrupts_are_not_caught(tmp_path, monkeypatch, exc):
    def interrupt(*_):
        raise exc()

    monkeypatch.setitem(ALGORITHMS, "exact", interrupt)
    path = write_experiment(tmp_path / "experiment.json", [SCENARIO])
    with pytest.raises(exc):
        run_experiment(path, tmp_path / "results")


def test_source_changed_after_import_rejected(tmp_path, monkeypatch):
    path = write_experiment(tmp_path / "experiment.json", [SCENARIO], ("greedy",))
    read_bytes = Path.read_bytes

    def changed(file):
        data = read_bytes(file)
        return data + b"# changed\n" if file.name == "greedy.py" else data

    monkeypatch.setattr(Path, "read_bytes", changed)
    with pytest.raises(ValueError, match="(?i)(code|source).*(changed|restart)"):
        run_experiment(path, tmp_path / "results", resume=True)


def test_source_changed_during_algorithm_is_not_persisted(tmp_path, monkeypatch):
    path = write_experiment(tmp_path / "experiment.json", [SCENARIO], ("greedy",))
    read_bytes = Path.read_bytes
    real = ALGORITHMS["greedy"]

    def changed(file):
        data = read_bytes(file)
        return data + b"# changed\n" if file.name == "greedy.py" else data

    def solve(instance, params):
        result = real(instance, params)
        monkeypatch.setattr(Path, "read_bytes", changed)
        return result

    monkeypatch.setitem(ALGORITHMS, "greedy", solve)
    with pytest.raises(ValueError, match="code has changed"):
        run_experiment(path, tmp_path / "results")
    assert not list((tmp_path / "results").rglob("*-greedy.json"))


def test_real_source_edit_after_import_requires_restart(tmp_path):
    source = tmp_path / "src"
    shutil.copytree(ROOT / "src" / "wapopt", source / "wapopt",
                    ignore=shutil.ignore_patterns("__pycache__"))
    experiment = write_experiment(tmp_path / "experiment.json", [SCENARIO], ("greedy",))
    script = (
        "from pathlib import Path\n"
        "from wapopt.experiments import run_experiment\n"
        f"source = Path({str(source / 'wapopt' / 'algorithms' / 'greedy.py')!r})\n"
        "source.write_bytes(source.read_bytes() + b'\\n# changed\\n')\n"
        f"run_experiment(Path({str(experiment)!r}), Path({str(tmp_path / 'out')!r}), "
        "resume=True)\n"
    )
    env = {**os.environ, "PYTHONPATH": str(source), "PYTHONDONTWRITEBYTECODE": "1"}
    process = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env,
                             text=True, capture_output=True)
    assert process.returncode != 0
    assert "Package code has changed since import" in process.stderr
    assert not (tmp_path / "out").exists()


def test_restart_after_code_change_does_not_resume_old_results(tmp_path):
    source = tmp_path / "src"
    shutil.copytree(ROOT / "src" / "wapopt", source / "wapopt",
                    ignore=shutil.ignore_patterns("__pycache__"))
    experiment = write_experiment(tmp_path / "experiment.json", [SCENARIO], ("greedy",))
    script = (
        "from pathlib import Path\n"
        "from wapopt.experiments import run_experiment\n"
        f"print(run_experiment(Path({str(experiment)!r}), "
        f"Path({str(tmp_path / 'out')!r}), resume=True))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(source), "PYTHONDONTWRITEBYTECODE": "1"}
    first = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env,
                           text=True, capture_output=True, check=True)
    original = Path(first.stdout.strip())
    before = original.read_bytes()
    code = source / "wapopt" / "algorithms" / "greedy.py"
    code.write_bytes(code.read_bytes() + b"\n# changed\n")
    second = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env,
                            text=True, capture_output=True, check=True)
    assert Path(second.stdout.strip()) != original
    assert original.read_bytes() == before


def test_stale_timestamp_bytecode_can_be_cleared(tmp_path):
    source = tmp_path / "src"
    shutil.copytree(ROOT / "src" / "wapopt", source / "wapopt",
                    ignore=shutil.ignore_patterns("__pycache__"))
    code = source / "wapopt" / "geometry.py"
    cache = Path(py_compile.compile(str(code), doraise=True))
    original = code.read_bytes()
    stat = code.stat()
    assert b"TOLERANCE = 1e-9" in original
    code.write_bytes(original.replace(b"TOLERANCE = 1e-9", b"TOLERANCE = 1e-6", 1))
    os.utime(code, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    script = "from wapopt.geometry import TOLERANCE; print(TOLERANCE)"
    env = {**os.environ, "PYTHONPATH": str(source), "PYTHONDONTWRITEBYTECODE": "1"}
    stale = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env,
                           text=True, capture_output=True, check=True)
    assert float(stale.stdout) == 1e-9
    cache.unlink()
    fresh = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env,
                           text=True, capture_output=True, check=True)
    assert float(fresh.stdout) == 1e-6


def test_import_reload_and_reimport_leave_meta_path_unchanged(tmp_path):
    script = (
        "import importlib, sys\n"
        "before = tuple(sys.meta_path)\n"
        "import wapopt\n"
        "import wapopt.experiments\n"
        "assert tuple(sys.meta_path) == before\n"
        "importlib.reload(wapopt)\n"
        "assert tuple(sys.meta_path) == before\n"
        "for name in list(sys.modules):\n"
        "    if name == 'wapopt' or name.startswith('wapopt.'):\n"
        "        del sys.modules[name]\n"
        "import wapopt.experiments\n"
        "assert tuple(sys.meta_path) == before\n"
        "wapopt.experiments._verify_code()\n"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    process = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env,
                             text=True, capture_output=True)
    assert process.returncode == 0, process.stderr


def test_cli_experiment_and_resume_with_coverage_source_discovery(tmp_path):
    experiment = write_experiment(tmp_path / "experiment.json", [SCENARIO], ("greedy",))
    sources = ",".join(("wapopt.config", "wapopt.generator", "wapopt.generators",
                        "wapopt.validation", "wapopt.assignment", "wapopt.algorithms"))
    command = [sys.executable, "-m", "coverage", "run",
               f"--data-file={tmp_path / 'coverage'}", f"--source={sources}",
               "-m", "wapopt.cli", "experiment", "--config", str(experiment),
               "--out", str(tmp_path / "out"), "--resume"]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    first = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    summary = Path(first.stdout.strip())
    assert summary.is_file()
    before = summary.read_bytes()
    second = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    assert second.returncode == 0, second.stderr
    assert Path(second.stdout.strip()) == summary
    assert summary.read_bytes() == before


def test_file_placement_sources_are_separate_conditions(tmp_path):
    from wapopt.plotting import _conditions, _group, _read_summary, summarize_results

    bases = []
    for index in range(2):
        directory = tmp_path / str(index)
        directory.mkdir()
        data = json.loads(SCENARIO.read_text(encoding="utf-8"))
        data["candidates"]["placement"] = {"mode": "file", "path": "sites.csv"}
        base = directory / "scenario.json"
        base.write_text(json.dumps(data), encoding="utf-8")
        (directory / "sites.csv").write_text(
            f"id,x_m,y_m\nsite,{1 + index},1\n", encoding="utf-8")
        bases.append(base)
    path = write_experiment(tmp_path / "experiment.json", bases, ("greedy",), count=2)
    summary = run_experiment(path, tmp_path / "results")
    rows = _read_summary(summary)
    _conditions(rows, summary.parent)
    assert len({_group(row) for row in rows}) == 2
    assert sorted(sum(_group(row) == group for row in rows)
                  for group in {_group(row) for row in rows}) == [2, 2]
    assert len(summarize_results(summary.parent)) == 5
    for base in bases:
        (base.parent / "sites.csv").unlink()
    _conditions(_read_summary(summary), summary.parent)
    (summary.parent / "conditions.json").unlink()
    with pytest.raises(ValueError, match="Legacy file-placement.*provenance"):
        _conditions(_read_summary(summary), summary.parent)


def test_file_source_change_during_generation_is_rejected(tmp_path, monkeypatch):
    import wapopt.experiments as module

    data = json.loads(SCENARIO.read_text(encoding="utf-8"))
    data["candidates"]["placement"] = {"mode": "file", "path": "sites.csv"}
    base = tmp_path / "scenario.json"
    base.write_text(json.dumps(data), encoding="utf-8")
    source = tmp_path / "sites.csv"
    source.write_text("id,x_m,y_m\nsite,1,1\n", encoding="utf-8")
    path = write_experiment(tmp_path / "experiment.json", [base], ("greedy",))
    real = module.generate_instance

    def generate(config):
        instance = real(config)
        source.write_text("id,x_m,y_m\nsite,2,1\n", encoding="utf-8")
        return instance

    monkeypatch.setattr(module, "generate_instance", generate)
    with pytest.raises(ValueError, match="Candidate source changed"):
        run_experiment(path, tmp_path / "results")
    assert not list((tmp_path / "results").rglob("instances/*.json"))


def test_legacy_non_file_results_can_still_be_plotted(tmp_path):
    from wapopt.plotting import summarize_results

    path = write_experiment(tmp_path / "experiment.json", [SCENARIO], ("greedy",))
    summary = run_experiment(path, tmp_path / "results")
    (summary.parent / "conditions.json").unlink()
    assert len(summarize_results(summary.parent)) == 5


def test_resume_rejects_missing_provenance(tmp_path):
    path = write_experiment(tmp_path / "experiment.json", [SCENARIO], ("greedy",))
    summary = run_experiment(path, tmp_path / "results")
    (summary.parent / "conditions.json").unlink()
    with pytest.raises(ValueError, match="provenance is missing"):
        run_experiment(path, tmp_path / "results", resume=True)
