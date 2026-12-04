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
from typing import Any

import numpy as np

from wapopt import _INITIAL_CODE_FINGERPRINT, _code_fingerprint
from wapopt._io import atomic_text_write, reject_alias
from wapopt.algorithms import ALGORITHMS
from wapopt.config import ConfigError, _json_load, load_config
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


def _scenario_path(value: str, config_path: Path) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError("base_scenario: expected a nonempty path")
    path = Path(value)
    if path.is_absolute():
        return path
    for parent in (Path.cwd(), config_path.parent, *config_path.parents):
        candidate = parent / path
        if candidate.is_file():
            return candidate.resolve()
    raise ConfigError(f"base_scenario: file not found: {value}")


def _experiment(path: Path) -> tuple[dict, list[Path], list[tuple[str, AlgorithmParams]]]:
    data = _read_json(path)
    allowed = {"name", "base_scenario", "base_scenarios", "seeds", "sweep",
               "algorithms", "time_limit_s"}
    if not isinstance(data, dict) or set(data) - allowed:
        raise ConfigError("experiment: expected an object with known keys")
    name = data.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ConfigError("name: expected letters, digits, underscores or hyphens")
    if ("base_scenario" in data) == ("base_scenarios" in data):
        raise ConfigError("experiment: specify base_scenario or base_scenarios")
    bases = data.get("base_scenarios", [data.get("base_scenario")])
    if not isinstance(bases, list) or not bases:
        raise ConfigError("base_scenarios: expected a nonempty list")
    paths = [_scenario_path(value, path.resolve()) for value in bases]
    if len(set(paths)) != len(paths):
        raise ConfigError("base_scenarios: duplicate paths")
    seeds = data.get("seeds")
    if (not isinstance(seeds, dict) or set(seeds) != {"start", "count"}
            or type(seeds["start"]) is not int or seeds["start"] < 0
            or type(seeds["count"]) is not int or seeds["count"] < 1):
        raise ConfigError("seeds: expected nonnegative start and positive count")
    sweep = data.get("sweep", {})
    if (not isinstance(sweep, dict) or any(
        not isinstance(k, str) or not isinstance(v, list) or not v
        or len({_canonical(x) for x in v}) != len(v) for k, v in sweep.items()
    ) or "seed" in sweep):
        raise ConfigError("sweep: expected paths with nonempty unique value lists")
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
        if "time_limit_s" not in values:
            values["time_limit_s"] = data.get("time_limit_s")
        try:
            params = AlgorithmParams(**values)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"algorithms.{entry['name']}: {exc}") from exc
        parsed.append((entry["name"], params))
    if len({name for name, _ in parsed}) != len(parsed):
        raise ConfigError("algorithms: duplicate names")
    return data, paths, parsed


def _run_dir(root: Path, name: str, identity: str, resume: bool,
             config: dict, environment: dict, inputs: list[Path]) -> Path:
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


def run_experiment(config_path: Path, out_dir: Path, *, resume: bool = False,
                   debug: bool = False) -> Path:
    """Run each sweep/seed once per algorithm; return the summary CSV path."""
    config_path, out_dir = Path(config_path), Path(out_dir)
    _verify_code()
    config, paths, algorithms = _experiment(config_path)
    bases = [load_config(path) for path in paths]
    sweep = config.get("sweep", {})
    keys = sorted(sweep)
    jobs = []
    sources = set()
    inputs = [config_path, *paths]
    for base, path in zip(bases, paths):
        for values in itertools.product(*(sweep[k] for k in keys)):
            overrides = [f"{key}={_canonical(value)}" for key, value in zip(keys, values)]
            for seed in range(config["seeds"]["start"],
                              config["seeds"]["start"] + config["seeds"]["count"]):
                scenario = load_config(path, [*overrides, f"seed={seed}"])
                placement = scenario.candidates.placement
                source_hash = None
                if placement.mode == "file":
                    source = (scenario.source_dir / placement.path).resolve()
                    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
                    sources.add(source_hash)
                    inputs.append(source)
                key = _hash({"base": base.to_dict(), "sweep": dict(zip(keys, values)),
                             "seed": seed, "source": source_hash})
                jobs.append((scenario, key, source_hash))
    if len({key for _, key, _ in jobs}) != len(jobs):
        raise ConfigError("experiment: duplicate scenario and sweep identities")
    environment = _environment()
    _verify_code()
    conditions = {key: source_hash for _, key, source_hash in jobs}
    identity = _hash({"format_version": 4, "experiment": config,
                      "bases": [b.to_dict() for b in bases],
                      "sources": sorted(sources), "conditions": conditions,
                      "environment": environment})
    environment = {**environment, "identity": identity}
    directory = _run_dir(out_dir, config["name"], identity, resume,
                         config, environment, inputs)
    conditions_path = directory / "conditions.json"
    reject_alias(conditions_path, inputs)
    if conditions_path.exists():
        if _read_json(conditions_path) != conditions:
            raise ValueError("Stored source provenance does not match")
    else:
        if any((directory / name).is_dir() and any((directory / name).iterdir())
               for name in ("instances", "runs")):
            raise ValueError("Stored source provenance is missing")
        _write_json(conditions_path, conditions)
    instances, runs = directory / "instances", directory / "runs"
    instances.mkdir(exist_ok=True)
    runs.mkdir(exist_ok=True)
    rows = []
    for scenario, key, source_hash in jobs:
        _verify_code()
        if source_hash is not None:
            source = (scenario.source_dir / scenario.candidates.placement.path).resolve()
            if hashlib.sha256(source.read_bytes()).hexdigest() != source_hash:
                raise ValueError("Candidate source changed during experiment")
        instance_path = instances / f"{key}.json"
        reject_alias(instance_path, inputs)
        if instance_path.exists():
            instance = load_instance(instance_path)
            if instance.metadata["config"] != scenario.to_dict():
                raise ValueError("Stored instance configuration does not match")
        else:
            instance = generate_instance(scenario)
            _verify_code()
            if (source_hash is not None
                    and hashlib.sha256(source.read_bytes()).hexdigest() != source_hash):
                raise ValueError("Candidate source changed during experiment")
            save_instance(instance, instance_path)
            instance = load_instance(instance_path)
        instance_rows = []
        for algorithm, params in algorithms:
            _verify_code()
            run_path = runs / f"{key}-{algorithm}.json"
            reject_alias(run_path, [*inputs, instance_path])
            run_id = _hash({"instance_key": key, "algorithm": algorithm,
                            "params": params.__dict__})
            if run_path.exists():
                data = _read_json(run_path)
                if (data.get("algorithm") != algorithm
                        or data.get("params") != params.__dict__
                        or data.get("time_limit_s") != params.time_limit_s
                        or data.get("stats", {}).get("run_id") != run_id
                        or data.get("stats", {}).get("instance_key") != key):
                    raise ValueError("Stored run parameters do not match")
            else:
                result = solve_checked(instance, algorithm, params,
                                       isolate_exceptions=True, debug=debug)
                _verify_code()
                result = replace(result, stats={**result.stats, "run_id": run_id,
                                                "instance_key": key})
                save_run_result(result, run_path)
                data = result.to_dict()
            instance_rows.append(_row(config["name"], instance, data, key, run_id))
        optimum = next((r["cost"] for r in instance_rows
                        if r["algorithm"] == "exact" and r["status"] == "optimal"
                        and r["valid"]), None)
        for row in instance_rows:
            row["optimal_cost"] = optimum
            if row["valid"] and optimum is not None and optimum > 0:
                row["gap_pct"] = _gap_percentage(row["cost"], optimum)
        rows.extend(instance_rows)
    summary = directory / "summary.csv"
    spreadsheet = directory / "summary_spreadsheet.csv"
    protected = [*inputs, *instances.glob("*.json"), *runs.glob("*.json"),
                 directory / "experiment.json", directory / "environment.json",
                 directory / "manifest.json", conditions_path]
    reject_alias(summary, protected)
    reject_alias(spreadsheet, [*protected, summary])

    def write_csv(stream, export_rows):
        writer = csv.DictWriter(stream, fieldnames=SUMMARY_COLUMNS)
        writer.writeheader()
        writer.writerows(export_rows)

    def spreadsheet_value(value):
        if isinstance(value, str) and (
                value.lstrip(" ").startswith(("\t", "\r", "\n"))
                or value.lstrip().startswith(("=", "+", "-", "@"))):
            return "'" + value
        return value

    _verify_code()
    atomic_text_write(summary, lambda stream: write_csv(stream, rows), newline="")
    safe_rows = [{key: spreadsheet_value(value) for key, value in row.items()}
                 for row in rows]
    atomic_text_write(spreadsheet, lambda stream: write_csv(stream, safe_rows), newline="")
    return summary
