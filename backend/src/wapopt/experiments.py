"""Reproducible sequential experiment runs and CSV summaries."""

from __future__ import annotations

import csv
import hashlib
import importlib.metadata
import itertools
import json
import logging
import math
import os
import platform
import re
import sys
import tempfile
import time
import traceback
from dataclasses import replace
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

import numpy as np

from wapopt import _INITIAL_CODE_FINGERPRINT, _code_fingerprint
from wapopt._io import atomic_text_write, reject_alias
from wapopt.algorithms import ALGORITHMS
from wapopt.config import ConfigError, _json_load, _validate_override_path, config_from_dict
from wapopt.generator import generate_instance
from wapopt.instance import Instance, load_instance, save_instance
from wapopt.solution import AlgorithmParams, RunResult, Solution, save_run_result
from wapopt.validation import validate_solution

SUMMARY_COLUMNS = [
    "experiment", "instance_id", "scenario", "distribution", "seed", "n", "m",
    "density_per_100m2", "algorithm", "status", "valid", "cost", "n_active",
    "unassigned", "max_load_ratio", "runtime_s", "time_limit_s", "optimal_cost",
    "gap_pct", "instance_key", "run_id",
]
logger = logging.getLogger(__name__)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def experiment_hash(value: Any) -> str:
    """Return the canonical hash used in experiment identities."""
    return _hash(value)


def _read_json(path: Path) -> Any:
    return _json_load(path.read_text(encoding="utf-8"), str(path))


def _write_json(path: Path, value: Any) -> None:
    text = json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    atomic_text_write(path, lambda stream: stream.write(text))


def _environment() -> dict[str, Any]:
    distributions = sorted((dist.metadata.get("Name", ""), dist.version)
                           for dist in importlib.metadata.distributions())
    settings = ("PYTHONHASHSEED", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                "MKL_NUM_THREADS", "BLIS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
                "OPENBLAS_CORETYPE")
    return {
        "implementation": _code_fingerprint(),
        "python": platform.python_version(),
        "python_build": sys.version,
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "numpy": np.__version__,
        "scipy": importlib.metadata.version("scipy"),
        "matplotlib": importlib.metadata.version("matplotlib"),
        "distributions": _hash(distributions),
        "settings": {key: os.environ.get(key) for key in settings},
    }


def _verify_code() -> None:
    if _code_fingerprint() != _INITIAL_CODE_FINGERPRINT:
        raise ValueError("Package code has changed since import; restart the process")


def solve_checked(instance: Instance, algorithm: str, params: AlgorithmParams, *,
                  isolate_exceptions: bool = False, debug: bool = False) -> RunResult:
    """Run an algorithm and independently verify its returned solution."""
    if algorithm not in ALGORITHMS:
        raise ValueError(f"Unknown algorithm: {algorithm}")
    start = time.perf_counter()
    try:
        result = ALGORITHMS[algorithm](instance, params)
    except Exception as exc:
        if not isolate_exceptions:
            raise
        message = f"Algorithm {algorithm} failed: {type(exc).__name__}: {exc}"
        logger.error("%s", message, exc_info=debug)
        result = RunResult(instance.instance_id, algorithm, params.__dict__.copy(),
                           "error", None, None, 0, time.perf_counter() - start,
                           params.time_limit_s, validate_solution(instance, None),
                           {"error": message, "traceback": traceback.format_exc()})
    if (result.instance_id != instance.instance_id or result.algorithm != algorithm
            or result.params != params.__dict__ or result.time_limit_s != params.time_limit_s):
        raise ValueError("Algorithm returned an inconsistent run identity")
    if result.status not in {"optimal", "feasible", "no_solution", "infeasible",
                             "timeout", "error"}:
        raise ValueError("Algorithm returned an invalid status")
    if (isinstance(result.runtime_s, bool) or not isinstance(result.runtime_s, (int, float))
            or not math.isfinite(result.runtime_s) or result.runtime_s < 0):
        raise ValueError("Algorithm returned an invalid runtime")
    report = validate_solution(instance, result.solution)
    if result.solution is not None and not report.valid:
        raise ValueError("Algorithm returned an invalid solution")
    if result.status in ("optimal", "feasible") and not report.valid:
        raise ValueError("Algorithm returned a successful status without a valid solution")
    if result.status in ("no_solution", "infeasible") and result.solution is not None:
        raise ValueError("Algorithm returned a solution with an inconsistent status")
    if not isinstance(result.stats, dict):
        raise ValueError("Algorithm returned invalid stats")
    return replace(result, validation=report, cost=report.cost if report.valid else None,
                   n_active=len(result.solution.active) if report.valid else 0)


def solution_from_run(data: Any, instance: Instance) -> Solution | None:
    """Read a solution or run object and check its instance identity."""
    if not isinstance(data, dict):
        raise ValueError("Solution file must contain an object")
    if "solution" in data:
        if data.get("instance_id") != instance.instance_id:
            raise ValueError("Solution instance_id does not match the instance")
        data = data["solution"]
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) != {"active", "assignment"}:
        raise ValueError("Solution must contain active and assignment")
    solution = Solution(**data)
    validate_solution(instance, solution)
    return solution


def resolve_scenario_path(value: str, *, source_dir: Path) -> Path:
    """Resolve a scenario reference, searching cwd before source_dir and its parents.

    Absolute paths and references outside source_dir are supported by the CLI.
    """
    if not isinstance(value, str) or not value:
        raise ConfigError("base_scenario: expected a nonempty path")
    if "\0" in value:
        raise ConfigError("base_scenario: path contains a NUL character")
    try:
        path = Path(value)
        if path.is_absolute():
            return path.resolve()
        directory = Path(source_dir).resolve()
        for parent in (Path.cwd(), directory, *directory.parents):
            candidate = parent / path
            if candidate.is_file():
                return candidate.resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        raise ConfigError(f"base_scenario: invalid path {value!r}: {exc}") from exc
    raise ConfigError(f"base_scenario: file not found: {value}")


def parse_experiment(
    data: dict, *, source_dir: Path,
) -> tuple[list[Path | dict], list[tuple[str, AlgorithmParams]]]:
    """Validate metadata; return resolved bases and parsed algorithm parameters."""
    allowed = {"name", "base_scenario", "base_scenarios", "seeds", "sweep",
               "algorithms", "time_limit_s"}
    if not isinstance(data, dict):
        raise ConfigError("experiment: expected an object")
    if set(data) - allowed:
        raise ConfigError(f"experiment: unsupported keys: {set(data) - allowed}")
    name = data.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ConfigError("name: expected letters, digits, underscores or hyphens")
    if ("base_scenario" in data) == ("base_scenarios" in data):
        raise ConfigError("experiment: specify base_scenario or base_scenarios")
    bases = data.get("base_scenarios", [data.get("base_scenario")])
    if not isinstance(bases, list) or not bases:
        raise ConfigError("base_scenarios: expected a nonempty list")
    paths = [value if isinstance(value, dict)
             else resolve_scenario_path(value, source_dir=source_dir)
             for value in bases]
    try:
        identities = [_canonical(value) if isinstance(value, dict) else value
                      for value in paths]
    except (TypeError, ValueError, RecursionError) as exc:
        raise ConfigError(f"base_scenarios: invalid JSON value: {exc}") from exc
    if len(set(identities)) != len(paths):
        raise ConfigError("base_scenarios: duplicate paths")
    seeds = data.get("seeds")
    if (not isinstance(seeds, dict) or set(seeds) != {"start", "count"}
            or type(seeds["start"]) is not int or seeds["start"] < 0
            or type(seeds["count"]) is not int or seeds["count"] < 1):
        raise ConfigError("seeds: expected nonnegative start and positive count")
    sweep = data.get("sweep", {})
    try:
        invalid_sweep = (not isinstance(sweep, dict) or any(
            not isinstance(k, str) or not isinstance(v, list) or not v
            or len({_canonical(x) for x in v}) != len(v) for k, v in sweep.items()
        ) or "seed" in sweep)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ConfigError(f"sweep: invalid JSON value: {exc}") from exc
    if invalid_sweep:
        raise ConfigError("sweep: expected paths with nonempty unique value lists")
    return paths, _parse_algorithms(data)


def _parse_algorithms(data: dict) -> list[tuple[str, AlgorithmParams]]:
    """Validate the algorithm declarations independently of external scenario files."""
    try:
        AlgorithmParams(time_limit_s=data.get("time_limit_s"))
    except ValueError as exc:
        raise ConfigError(f"time_limit_s: {exc}") from exc
    algorithms = data.get("algorithms")
    if not isinstance(algorithms, list) or not algorithms:
        raise ConfigError("algorithms: expected a nonempty list")
    parsed = []
    for entry in algorithms:
        if (not isinstance(entry, dict) or set(entry) - {"name", "params"}
                or not isinstance(entry.get("name"), str)
                or entry.get("name") not in ALGORITHMS
                or not isinstance(entry.get("params", {}), dict)):
            raise ConfigError("algorithms: invalid algorithm or parameters")
        values = dict(entry.get("params", {}))
        if ("time_limit_s" in data and "time_limit_s" in values
                and values["time_limit_s"] != data["time_limit_s"]):
            raise ConfigError("time_limit_s: algorithm limit conflicts with experiment limit")
        if "time_limit_s" not in values:
            values["time_limit_s"] = data.get("time_limit_s")
        try:
            params = AlgorithmParams(**values)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"algorithms.{entry['name']}: {exc}") from exc
        parsed.append((entry["name"], params))
    if len({name for name, _ in parsed}) != len(parsed):
        raise ConfigError("algorithms: duplicate names")
    if len({params.time_limit_s for _, params in parsed}) != 1:
        raise ConfigError("time_limit_s: all algorithms must use the same time limit")
    return parsed


def _read_config_json(path: Path) -> Any:
    try:
        return _read_json(path)
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def _load_bases(paths: list[Path | dict], source_dir: Path):
    bases = []
    for path in paths:
        raw = _read_config_json(path) if isinstance(path, Path) else path
        directory = path.resolve().parent if isinstance(path, Path) else Path(source_dir)
        bases.append((raw, config_from_dict(raw, source_dir=directory), directory))
    return bases


def _scenario_combinations(bases: list, sweep: dict):
    keys = sorted(sweep)
    for raw, base, base_dir in bases:
        for values in itertools.product(*(sweep[key] for key in keys)):
            overrides = [override for key, value in zip(keys, values)
                         for override in _sweep_overrides(key, value)]
            yield raw, base, base_dir, overrides, dict(zip(keys, values))


def scenario_variants(data: dict, *, source_dir: Path) -> list[tuple[dict, Path]]:
    """Validate and expand every base/sweep combination without generating instances."""
    paths, _ = parse_experiment(data, source_dir=source_dir)
    return [(config_from_dict(raw, source_dir=directory, overrides=overrides).to_dict(),
             directory)
            for raw, _, directory, overrides, _ in
            _scenario_combinations(_load_bases(paths, source_dir), data.get("sweep", {}))]


def validate_experiment(data: dict, *, source_dir: Path) -> None:
    """Validate metadata and variants without generating instances or reading CSV files."""
    scenario_variants(data, source_dir=source_dir)


def load_experiment(path: Path) -> dict:
    """Read and validate a JSON experiment, preserving its original mapping."""
    path = Path(path).resolve()
    data = _read_config_json(path)
    validate_experiment(data, source_dir=path.parent)
    return data


def _run_dir(root: Path, name: str, identity: str, resume: bool,
             config: dict, environment: dict, inputs: list[Path],
             resume_dir: Path | None = None) -> Path:
    if resume_dir is not None:
        directory = Path(resume_dir)
        if not directory.is_dir():
            raise ValueError("Resume directory does not exist")
        if _read_json(directory / "manifest.json").get("identity") != identity:
            raise ValueError("Stored experiment identity does not match")
        if _read_json(directory / "environment.json") != environment:
            raise ValueError("Stored environment metadata does not match")
        if _read_json(directory / "experiment.json") != config:
            raise ValueError("Stored experiment metadata does not match")
        return directory
    parent = root / name
    parent.mkdir(parents=True, exist_ok=True)
    if resume:
        for directory in sorted(parent.iterdir(), reverse=True):
            manifest = directory / "manifest.json"
            if directory.is_dir() and manifest.is_file():
                if _read_json(manifest).get("identity") == identity:
                    if _read_json(directory / "environment.json") != environment:
                        raise ValueError("Stored environment metadata does not match")
                    if _read_json(directory / "experiment.json") != config:
                        raise ValueError("Stored experiment metadata does not match")
                    return directory
    stamp = datetime.now().astimezone().strftime("%Y%m%dT%H%M%S%f")
    directory = Path(tempfile.mkdtemp(prefix=f"{stamp}-{identity[:8]}-", dir=parent))
    for name in ("manifest.json", "experiment.json", "environment.json"):
        reject_alias(directory / name, inputs)
    _write_json(directory / "experiment.json", config)
    _write_json(directory / "environment.json", environment)
    _write_json(directory / "manifest.json", {"identity": identity})
    return directory


def _row(name: str, instance: Instance, data: dict, key: str, run_id: str) -> dict[str, Any]:
    report = validate_solution(instance, solution_from_run(data, instance))
    if report.__dict__ != data.get("validation"):
        raise ValueError("Stored validation report does not match the solution")
    if data.get("status") not in {"optimal", "feasible", "no_solution", "infeasible",
                                  "timeout", "error"}:
        raise ValueError("Stored run has an invalid status")
    if data["status"] in {"optimal", "feasible"} and not report.valid:
        raise ValueError("Stored successful run has no valid solution")
    if data["status"] in {"no_solution", "infeasible"} and data["solution"] is not None:
        raise ValueError("Stored run has an inconsistent status")
    if data.get("cost") != (report.cost if report.valid else None):
        raise ValueError("Stored run cost does not match the solution")
    if data.get("n_active") != (len(data["solution"]["active"]) if report.valid else 0):
        raise ValueError("Stored run active count does not match the solution")
    runtime = data.get("runtime_s")
    if (isinstance(runtime, bool) or not isinstance(runtime, (int, float))
            or not math.isfinite(runtime) or runtime < 0):
        raise ValueError("Stored run runtime is invalid")
    candidates = {c.id: c for c in instance.candidates}
    ratios = [load / candidates[key].capacity_mbps
              for key, load in report.loads_mbps.items()]
    meta = instance.metadata
    return {
        "experiment": name, "instance_id": instance.instance_id,
        "scenario": meta["scenario"],
        "distribution": meta["config"]["users"]["distribution"]["mode"],
        "seed": meta["seed"], "n": len(instance.users), "m": len(instance.candidates),
        "density_per_100m2": meta["config"]["users"]["count"].get(
            "density_per_100m2", len(instance.users) * 100 / (
                instance.area.width_m * instance.area.height_m)),
        "algorithm": data["algorithm"], "status": data["status"], "valid": report.valid,
        "cost": report.cost if report.valid else None,
        "n_active": len(data["solution"]["active"]) if report.valid else 0,
        "unassigned": len(report.unassigned), "max_load_ratio": max(ratios, default=0),
        "runtime_s": data["runtime_s"], "time_limit_s": data["time_limit_s"],
        "optimal_cost": None, "gap_pct": None, "instance_key": key, "run_id": run_id,
    }


def _gap_percentage(cost: float | int, optimum: float | int) -> float:
    # Costs may be floats or arbitrarily large integers from validation.
    gap = 100 * (Fraction(cost) - Fraction(optimum)) / Fraction(optimum)
    try:
        return float(gap)
    except OverflowError:
        return math.inf if gap > 0 else -math.inf


def validate_experiment_row(name: str, instance: Instance, data: dict,
                            key: str, run_id: str) -> dict[str, Any]:
    """Validate a stored run against its instance and return its summary row."""
    return _row(name, instance, data, key, run_id)


def _sweep_overrides(path: str, value: Any) -> list[str]:
    _validate_override_path(path.split("."))
    if isinstance(value, dict):
        return [override for key, child in value.items()
                for override in _sweep_overrides(f"{path}.{key}", child)]
    return [f"{path}={_canonical(value)}"]


def _sweep_value(key: str, value: Any) -> Any:
    if isinstance(value, dict):
        if key == "area" and set(value) == {"width_m", "height_m"}:
            return f"{value['width_m']:g}x{value['height_m']:g}"
        return _canonical(value)
    if isinstance(value, list):
        return _canonical(value)
    return value


def _set_gaps(rows: list[dict[str, Any]]) -> None:
    optima = {row["instance_key"]: row["cost"] for row in rows
              if row["algorithm"] == "exact" and row["status"] == "optimal"
              and row["valid"]}
    for row in rows:
        optimum = optima.get(row["instance_key"])
        row["optimal_cost"] = optimum
        row["gap_pct"] = (_gap_percentage(row["cost"], optimum)
                          if row["valid"] and optimum is not None and optimum > 0
                          else None)


def _spreadsheet_value(value: Any) -> Any:
    if isinstance(value, str) and (
            value.lstrip(" ").startswith(("\t", "\r", "\n"))
            or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def spreadsheet_value(value: Any) -> Any:
    """Neutralize a value which could be interpreted as a spreadsheet formula."""
    return _spreadsheet_value(value)


def _write_summary(path: Path, columns: list[str], rows: list[dict],
                   *, spreadsheet: bool = False) -> None:
    def write(stream):
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _spreadsheet_value(value) for key, value in row.items()}
                            if spreadsheet else row)
        stream.flush()
        os.fsync(stream.fileno())

    atomic_text_write(path, write, newline="")


def _append_summary(path: Path, columns: list[str], row: dict,
                    *, spreadsheet: bool = False) -> None:
    if spreadsheet:
        row = {key: _spreadsheet_value(value) for key, value in row.items()}
    with path.open("a", encoding="utf-8", newline="") as stream:
        csv.DictWriter(stream, fieldnames=columns).writerow(row)
        stream.flush()
        os.fsync(stream.fileno())


def run_experiment(config_path: Path, out_dir: Path, *, resume: bool = False,
                   debug: bool = False, resume_dir: Path | None = None,
                   progress: Callable[[dict[str, Any]], None] | None = None,
                   directory_ready: Callable[[Path, str], None] | None = None) -> Path:
    """Run each sweep/seed once per algorithm; return the summary CSV path."""
    config_path, out_dir = Path(config_path), Path(out_dir)
    _verify_code()
    config = _read_config_json(config_path)
    paths, algorithms = parse_experiment(config, source_dir=config_path.resolve().parent)
    loaded_bases = _load_bases(paths, config_path.resolve().parent)
    bases = [base for _, base, _ in loaded_bases]
    sweep = config.get("sweep", {})
    keys = sorted(sweep)
    jobs = []
    sources = set()
    inputs = [config_path, *(path for path in paths if isinstance(path, Path))]
    for data, base, source_dir, overrides, values in _scenario_combinations(
        loaded_bases, sweep
    ):
        for seed in range(config["seeds"]["start"],
                          config["seeds"]["start"] + config["seeds"]["count"]):
            scenario = config_from_dict(data, source_dir=source_dir,
                                        overrides=[*overrides, f"seed={seed}"])
            placement = scenario.candidates.placement
            source_hash = None
            if placement.mode == "file":
                source = (scenario.source_dir / placement.path).resolve()
                source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
                sources.add(source_hash)
                inputs.append(source)
            key = _hash({"base": base.to_dict(), "sweep": values,
                         "seed": seed, "source": source_hash})
            jobs.append((scenario, key, source_hash, values))
    if len({key for _, key, _, _ in jobs}) != len(jobs):
        raise ConfigError("experiment: duplicate scenario and sweep identities")
    environment = _environment()
    _verify_code()
    conditions = {key: source_hash for _, key, source_hash, _ in jobs}
    identity = _hash({"format_version": 4, "experiment": config,
                      "bases": [b.to_dict() for b in bases],
                      "sources": sorted(sources), "conditions": conditions,
                      "environment": environment})
    environment = {**environment, "identity": identity}
    directory = _run_dir(out_dir, config["name"], identity, resume,
                         config, environment, inputs, resume_dir)
    conditions_path = directory / "conditions.json"
    reject_alias(conditions_path, inputs)
    instances, runs = directory / "instances", directory / "runs"
    summary = directory / "summary.csv"
    spreadsheet = directory / "summary_spreadsheet.csv"
    status_path = directory / "status.json"
    protected = [*inputs, *instances.glob("*.json"), *runs.glob("*.json"),
                 directory / "experiment.json", directory / "environment.json",
                 directory / "manifest.json", conditions_path]
    reject_alias(summary, protected)
    reject_alias(spreadsheet, [*protected, summary])
    reject_alias(status_path, [*protected, summary, spreadsheet])
    columns = [*SUMMARY_COLUMNS, *(f"sweep_{key}" for key in keys)]
    rows: list[dict[str, Any]] = []
    stored: dict[str, dict[str, Any]] = {}
    total = len(jobs) * len(algorithms)
    started_at = datetime.now().astimezone().isoformat()

    def emit(event: str, **fields: Any) -> None:
        if progress is not None:
            progress({"event": event, **fields})

    def status(state: str) -> None:
        _write_json(status_path, {"status": state, "completed_runs": len(rows),
                                  "total_runs": total, "started_at": started_at,
                                  "finished_at": (datetime.now().astimezone().isoformat()
                                                  if state != "running" else None)})

    def run_identity(key: str, algorithm: str, params: AlgorithmParams) -> str:
        return _hash({"instance_key": key, "algorithm": algorithm,
                      "params": params.__dict__})

    def checked_row(instance: Instance, data: dict, key: str, algorithm: str,
                    params: AlgorithmParams, values: dict) -> dict:
        run_id = run_identity(key, algorithm, params)
        if (not isinstance(data, dict) or data.get("algorithm") != algorithm
                or data.get("params") != params.__dict__
                or data.get("time_limit_s") != params.time_limit_s
                or not isinstance(data.get("stats"), dict)
                or data["stats"].get("run_id") != run_id
                or data["stats"].get("instance_key") != key):
            raise ValueError("Stored run parameters do not match")
        row = _row(config["name"], instance, data, key, run_id)
        row.update({f"sweep_{k}": _sweep_value(k, v) for k, v in values.items()})
        return row

    def check_source(scenario, source_hash):
        if source_hash is not None:
            source = (scenario.source_dir / scenario.candidates.placement.path).resolve()
            if hashlib.sha256(source.read_bytes()).hexdigest() != source_hash:
                raise ValueError("Candidate source changed during experiment")

    if directory_ready is not None:
        directory_ready(directory, started_at)
    try:
        status("running")
        if conditions_path.exists():
            if _read_json(conditions_path) != conditions:
                raise ValueError("Stored source provenance does not match")
        else:
            if any((directory / name).is_dir() and any((directory / name).iterdir())
                   for name in ("instances", "runs")):
                raise ValueError("Stored source provenance is missing")
            _write_json(conditions_path, conditions)
        instances.mkdir(exist_ok=True)
        runs.mkdir(exist_ok=True)
        # Verify every persisted run before rebuilding a possibly interrupted summary.
        for scenario, key, source_hash, values in jobs:
            _verify_code()
            check_source(scenario, source_hash)
            instance_path = instances / f"{key}.json"
            reject_alias(instance_path, [*inputs, summary, spreadsheet, status_path,
                                         conditions_path])
            run_paths = [(algorithm, params, runs / f"{key}-{algorithm}.json")
                         for algorithm, params in algorithms]
            for _, _, run_path in run_paths:
                reject_alias(run_path, [*inputs, instance_path, summary, spreadsheet,
                                        status_path, conditions_path])
            if any(path.exists() for _, _, path in run_paths):
                if not instance_path.exists():
                    raise ValueError("Stored run has no instance")
                instance = load_instance(instance_path)
                if instance.metadata["config"] != scenario.to_dict():
                    raise ValueError("Stored instance configuration does not match")
                for algorithm, params, run_path in run_paths:
                    if run_path.exists():
                        row = checked_row(instance, _read_json(run_path), key, algorithm,
                                          params, values)
                        rows.append(row)
                        stored[row["run_id"]] = row
        _verify_code()
        _set_gaps(rows)
        _write_summary(summary, columns, rows)
        _write_summary(spreadsheet, columns, rows, spreadsheet=True)
        status("running")
        emit("started", experiment_dir=str(directory.resolve()), total_runs=total,
             total_instances=len(jobs))
        index = 0
        for instance_index, (scenario, key, source_hash, values) in enumerate(jobs, 1):
            _verify_code()
            check_source(scenario, source_hash)
            instance_path = instances / f"{key}.json"
            if instance_path.exists():
                instance = load_instance(instance_path)
                if instance.metadata["config"] != scenario.to_dict():
                    raise ValueError("Stored instance configuration does not match")
            else:
                instance = generate_instance(scenario)
                _verify_code()
                check_source(scenario, source_hash)
                save_instance(instance, instance_path)
                instance = load_instance(instance_path)
            emit("instance_generated", index=instance_index, instance_id=instance.instance_id,
                 n=len(instance.users), m=len(instance.candidates))
            for algorithm, params in algorithms:
                index += 1
                _verify_code()
                run_id = run_identity(key, algorithm, params)
                skipped = run_id in stored
                if skipped:
                    row = stored[run_id]
                else:
                    emit("run_started", index=index, instance_id=instance.instance_id,
                         algorithm=algorithm)
                    result = solve_checked(instance, algorithm, params,
                                           isolate_exceptions=True, debug=debug)
                    _verify_code()
                    result = replace(result, stats={**result.stats, "run_id": run_id,
                                                    "instance_key": key})
                    run_path = runs / f"{key}-{algorithm}.json"
                    save_run_result(result, run_path)
                    row = checked_row(instance, result.to_dict(), key, algorithm, params, values)
                    previous_gaps = [(r["optimal_cost"], r["gap_pct"]) for r in rows]
                    rows.append(row)
                    _set_gaps(rows)
                    if previous_gaps != [(r["optimal_cost"], r["gap_pct"])
                                         for r in rows[:-1]]:
                        _write_summary(summary, columns, rows)
                        _write_summary(spreadsheet, columns, rows, spreadsheet=True)
                    else:
                        _append_summary(summary, columns, row)
                        _append_summary(spreadsheet, columns, row, spreadsheet=True)
                    status("running")
                fields = {"index": index, "instance_id": instance.instance_id,
                          "algorithm": algorithm, "status": row["status"],
                          "valid": row["valid"], "cost": row["cost"],
                          "runtime_s": row["runtime_s"]}
                if skipped:
                    fields["skipped"] = True
                emit("run_finished", **fields)
        _verify_code()
        status("finished")
        emit("finished", summary_csv=str(summary.resolve()), completed_runs=len(rows))
    except Exception:
        try:
            status("failed")
        except Exception:
            logger.exception("Could not write experiment failure status")
        raise
    return summary
