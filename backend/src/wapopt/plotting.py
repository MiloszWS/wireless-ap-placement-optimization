"""Instance maps and experiment summary plots."""

from __future__ import annotations

import csv
import copy
import hashlib
import json
import math
import textwrap
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.figure import Figure
from matplotlib.patches import Circle

from wapopt._io import reject_alias
from wapopt.experiments import SUMMARY_COLUMNS, _parse_algorithms, _read_json
from wapopt.instance import Instance, load_instance
from wapopt.solution import Solution
from wapopt.validation import validate_solution


def plot_instance(instance: Instance, solution: Solution | None = None) -> Figure:
    """Return a map figure; reject invalid solutions rather than plotting them."""
    report = validate_solution(instance, solution)
    if solution is not None and not report.valid:
        raise ValueError("Cannot plot an invalid solution")
    fig, ax = plt.subplots()
    ax.set(xlim=(0, instance.area.width_m), ylim=(0, instance.area.height_m),
           xlabel="x (m)", ylabel="y (m)", title=instance.instance_id)
    ax.set_aspect("equal")
    active = set(solution.active) if solution else set()
    candidates = {c.id: c for c in instance.candidates}
    for candidate in instance.candidates:
        selected = candidate.id in active
        ax.add_patch(Circle((candidate.x_m, candidate.y_m), candidate.radius_m,
                            fill=False, alpha=0.5 if selected else 0.15,
                            color="red" if selected else "gray"))
        ax.scatter(candidate.x_m, candidate.y_m, marker="^",
                   color="red" if selected else "gray")
        if selected:
            ax.annotate(f"{candidate.id}: {report.loads_mbps[candidate.id]:g}/"
                        f"{candidate.capacity_mbps:g}", (candidate.x_m, candidate.y_m))
    for user in instance.users:
        if solution:
            candidate = candidates[solution.assignment[user.id]]
            ax.plot([user.x_m, candidate.x_m], [user.y_m, candidate.y_m],
                    color="black", alpha=0.2, linewidth=0.5)
    ax.scatter([u.x_m for u in instance.users], [u.y_m for u in instance.users],
               s=[10 + 3 * u.demand_mbps for u in instance.users],
               c=[u.cluster if u.cluster is not None else -1 for u in instance.users],
               cmap="tab20", edgecolors="black", linewidths=0.3)
    fig.tight_layout()
    return fig


def _read_summary(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if (reader.fieldnames is None
                or not set(SUMMARY_COLUMNS[:-2]) <= set(reader.fieldnames)):
            raise ValueError("summary.csv is missing required columns")
        rows = list(reader)
    if not rows:
        raise ValueError("summary.csv contains no runs")
    seen = set()
    for row in rows:
        row["instance_key"] = row.get("instance_key") or row["instance_id"]
        if row["valid"] not in ("True", "False"):
            raise ValueError("summary.csv contains an invalid valid value")
        key = (row["instance_key"], row["algorithm"])
        if not all(key) or key in seen:
            raise ValueError("summary.csv contains a duplicate or missing run identity")
        seen.add(key)
        for field in ("n", "density_per_100m2", "runtime_s"):
            row[field] = float(row[field])
            if not math.isfinite(row[field]) or row[field] < 0:
                raise ValueError(f"summary.csv contains an invalid {field}")
        for field in ("cost", "gap_pct"):
            row[field] = float(row[field]) if row[field] else None
            if row[field] is not None and not math.isfinite(row[field]):
                raise ValueError(f"summary.csv contains an invalid {field}")
        row["time_limit_s"] = float(row["time_limit_s"]) if row["time_limit_s"] else None
        if (row["time_limit_s"] is not None
                and (not math.isfinite(row["time_limit_s"]) or row["time_limit_s"] < 0)):
            raise ValueError("summary.csv contains an invalid time_limit_s")
        row["valid"] = row["valid"] == "True"
        if row["valid"] and row["cost"] is None:
            raise ValueError("summary.csv contains a valid run without a cost")
    return rows


def _conditions(rows: list[dict], results: Path, experiment: dict | None = None) -> None:
    experiment_path = results / "experiment.json"
    paths = {path.stem: path for path in (results / "instances").glob("*.json")}
    if not experiment_path.exists() and not paths:
        for row in rows:
            row["_sweep"], row["_base"], row["_source"] = {}, f"m:{row['m']}", "unknown"
        return
    if experiment is None:
        experiment = _read_json(experiment_path) if experiment_path.exists() else {}
    sweep = experiment.get("sweep", {})
    keys = {row["instance_key"] for row in rows}
    conditions_path = results / "conditions.json"
    conditions = (json.loads(conditions_path.read_text(encoding="utf-8"))
                  if conditions_path.exists() else None)
    if conditions is not None and (not isinstance(conditions, dict)
            or any(value is not None and (
                not isinstance(value, str) or len(value) != 64
                or any(c not in "0123456789abcdef" for c in value))
                for value in conditions.values())):
        raise ValueError("Invalid or missing source provenance in conditions.json")
    instances = {key: load_instance(paths[key]) for key in keys if key in paths}
    provenance_keys = {key: key for key in instances}
    missing = keys - instances.keys()
    if missing:
        for key, path in paths.items():
            instance = instances.get(key) or load_instance(path)
            if instance.instance_id in missing:
                if instance.instance_id in instances:
                    raise ValueError(f"Ambiguous instance metadata for {instance.instance_id}")
                instances[instance.instance_id] = instance
                provenance_keys[instance.instance_id] = key
    for row in rows:
        instance = instances.get(row["instance_key"])
        if instance is None:
            raise ValueError(f"Missing instance metadata for {row['instance_key']}")
        original = instance.metadata["config"]
        placement = original["candidates"]["placement"]
        if conditions is None and placement["mode"] == "file":
            raise ValueError("Legacy file-placement results lack source provenance; "
                             "regenerate the experiment before plotting")
        provenance_key = provenance_keys[row["instance_key"]]
        if conditions is not None and provenance_key not in conditions:
            raise ValueError("Missing source provenance in conditions.json")
        source = conditions[provenance_key] if conditions is not None else None
        if (placement["mode"] == "file") != (source is not None):
            raise ValueError("Source provenance does not match instance placement")
        row["_source"] = source or ""
        config = copy.deepcopy(original)
        values = {}

        def parent_at(root, parts):
            current = root
            for part in parts:
                if isinstance(current, dict):
                    current = current.get(part)
                elif isinstance(current, list) and part.isdecimal() and int(part) < len(current):
                    current = current[int(part)]
                else:
                    return None
            return current

        for key in sorted(sweep):
            parts = key.split(".")
            parent = parent_at(original, parts[:-1])
            if isinstance(parent, dict):
                values[key] = parent.get(parts[-1])
            elif (isinstance(parent, list) and parts[-1].isdecimal()
                  and int(parts[-1]) < len(parent)):
                values[key] = parent[int(parts[-1])]
            else:
                values[key] = None
            parent = parent_at(config, parts[:-1])
            if isinstance(parent, dict):
                parent.pop(parts[-1], None)
            elif (isinstance(parent, list) and parts[-1].isdecimal()
                  and int(parts[-1]) < len(parent)):
                parent[int(parts[-1])] = None
        config.pop("seed", None)
        config.pop("scenario", None)
        users = config.get("users", {})
        if isinstance(users, dict):
            users.pop("count", None)
            distribution = users.get("distribution", {})
            if isinstance(distribution, dict):
                distribution.pop("mode", None)
        base = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        row["_base"] = hashlib.sha256(base.encode("utf-8")).hexdigest()[:8]
        row["_sweep"] = values


def _group(row: dict, *, failure: bool = False) -> tuple:
    sweep = tuple((key, json.dumps(value, ensure_ascii=False, sort_keys=True))
                  for key, value in row["_sweep"].items()
                  if key != "users.distribution.mode"
                  and (failure or not (key == "users.count"
                                       or key.startswith("users.count."))))
    size = (row["n"], row["density_per_100m2"], row["m"]) if failure else ()
    return (row["algorithm"], row["scenario"], row["distribution"], row["_base"],
            row["_source"], sweep, size)


def _label(group: tuple) -> str:
    algorithm, scenario, distribution, base, source, sweep, size = group
    parts = [algorithm, scenario, distribution]
    if base:
        parts.append(f"base={base}")
    if source:
        parts.append(f"source={source}")
    parts.extend(f"{key}={value}" for key, value in sweep)
    if size:
        parts.extend((f"n={size[0]:g}", f"density={size[1]:g}", f"m={size[2]}"))
    return " | ".join(parts)


def _series(rows: list[dict], x: str, y: str, ylabel: str, path: Path) -> None:
    fig, ax = plt.subplots()
    groups = sorted({_group(row) for row in rows})
    for group in groups:
        data = [r for r in rows if _group(r) == group and r[y] is not None
                and (y != "runtime_s" or r["status"] != "timeout")]
        xs = sorted({r[x] for r in data})
        if not xs:
            continue
        quartiles = np.array([np.percentile([r[y] for r in data if r[x] == value],
                                             [25, 50, 75]) for value in xs])
        ax.plot(xs, quartiles[:, 1], marker="o", label=_label(group))
        ax.fill_between(xs, quartiles[:, 0], quartiles[:, 2], alpha=0.2)
    if y == "runtime_s":
        for group in groups:
            timed_out = [r for r in rows if _group(r) == group
                         and r["status"] == "timeout" and r["time_limit_s"] is not None]
            xs = sorted({r[x] for r in timed_out})
            if xs:
                limits = [np.median([r["time_limit_s"] for r in timed_out if r[x] == value])
                          for value in xs]
                ax.scatter(xs, limits, marker="x", label=f"{_label(group)} timeout limit")
    ax.set(xlabel=x, ylabel=ylabel)
    if y in {"cost", "gap_pct"} and not ax.lines:
        message = ("No common valid instances" if not rows else "No gap values available")
        ax.text(0.5, 0.5, message, ha="center", va="center", transform=ax.transAxes)
    if ax.lines or ax.collections:
        ax.legend(loc="upper left", bbox_to_anchor=(1.02, 1), borderaxespad=0)
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)


def summarize_results(results: Path, out_dir: Path | None = None) -> list[Path]:
    """Plot medians and quartiles, common-instance costs, and failure rates."""
    results = Path(results)
    rows = _read_summary(results / "summary.csv")
    experiment_path = results / "experiment.json"
    experiment = _read_json(experiment_path) if experiment_path.exists() else None
    if experiment_path.exists():
        if not isinstance(experiment, dict):
            raise ValueError("experiment.json must contain an object")
        algorithms = {name for name, _ in _parse_algorithms(experiment)}
        if any(row["algorithm"] not in algorithms for row in rows):
            raise ValueError("summary.csv contains an algorithm not in experiment.json")
    else:
        algorithms = {r["algorithm"] for r in rows}
    _conditions(rows, results, experiment)
    out = Path(out_dir) if out_dir is not None else results / "plots"
    out.mkdir(parents=True, exist_ok=True)
    valid_by_instance = {}
    for row in rows:
        if row["valid"]:
            valid_by_instance.setdefault(row["instance_key"], set()).add(row["algorithm"])
    common = [r for r in rows if r["valid"]
              and valid_by_instance.get(r["instance_key"]) == algorithms]
    paths = [out / name for name in ("cost_vs_n.png", "runtime_vs_n.png",
                                     "cost_vs_density.png", "gap_vs_n.png",
                                     "failure_rate.png")]
    inputs = [results / "summary.csv", results / "experiment.json",
              results / "conditions.json",
              *(results / "instances").glob("*.json")]
    for path in paths:
        reject_alias(path, inputs)
    _series(common, "n", "cost", "Cost", paths[0])
    _series(rows, "n", "runtime_s", "Runtime (s)", paths[1])
    _series(common, "density_per_100m2", "cost", "Cost", paths[2])
    _series(common, "n", "gap_pct", "Gap to certified optimum (%)", paths[3])
    groups = sorted({_group(row, failure=True) for row in rows})
    fig, ax = plt.subplots(figsize=(12, max(4, len(groups) * 0.7)))
    counts = [sum(_group(r, failure=True) == group for r in rows) for group in groups]
    rates = [1 - sum(r["valid"] for r in rows if _group(r, failure=True) == group) / count
             for group, count in zip(groups, counts)]
    labels = [f"{_label(group)} | n={count} runs" for group, count in zip(groups, counts)]
    ax.barh(["\n".join(textwrap.wrap(label, width=65)) for label in labels], rates)
    ax.set(xlabel="Observed failure rate (reported runs only)", xlim=(0, 1))
    fig.tight_layout()
    fig.savefig(paths[4], bbox_inches="tight")
    plt.close(fig)
    return paths
