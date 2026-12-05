"""Nonblocking estimates based on validated backend configurations."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from wapopt_gui import texts
from wapopt_gui.services import backend_api
from wapopt_gui.state.form_model import ExperimentForm, NetworkForm


@dataclass(frozen=True)
class NetworkEstimate:
    n: int
    m: int


@dataclass(frozen=True)
class ExperimentEstimate:
    combinations: int
    instances: int
    runs: int
    networks: tuple[NetworkEstimate, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class QuickDiagnosis:
    mean_demand_mbps: float
    total_demand_mbps: float
    estimated_capacity_mbps: float | None
    grid_covered: bool | None


def _estimate(data: dict[str, Any], source_dir: Path,
              file_counts: Mapping[Path, int]) -> NetworkEstimate:
    area, count = data["area"], data["users"]["count"]
    n = (count["n"] if count["mode"] == "fixed" else
         math.floor(count["density_per_100m2"] * area["width_m"] * area["height_m"]
                    / 100 + 0.5))
    placement = data["candidates"]["placement"]
    if placement["mode"] == "grid":
        if "spacing_m" in placement:
            m = (max(1, math.ceil(area["width_m"] / placement["spacing_m"]))
                 * max(1, math.ceil(area["height_m"] / placement["spacing_m"])))
        else:
            m = placement["rows"] * placement["cols"]
    elif placement["mode"] == "random":
        m = placement["count"]
    else:
        path = (source_dir / placement["path"]).resolve()
        m = file_counts.get(path)
        if type(m) is not int or m < 1:
            raise ValueError(f"candidates.placement.path: load candidate count for {path}")
    return NetworkEstimate(n, m)


def estimate_network(
    form: NetworkForm, *, file_counts: Mapping[Path, int] | None = None,
) -> NetworkEstimate:
    return _estimate(form.to_dict(), form.source_dir, file_counts or {})


def quick_diagnosis(
    form: NetworkForm, *, file_counts: Mapping[Path, int] | None = None,
) -> QuickDiagnosis:
    data = form.to_dict()
    estimate = _estimate(data, form.source_dir, file_counts or {})
    demand = data["users"]["demand_mbps"]
    if demand["mode"] == "constant":
        mean = demand["value"]
    elif demand["mode"] in {"uniform", "uniform_int"}:
        mean = demand["min"] / 2 + demand["max"] / 2
    else:
        total_weight = sum(demand["weights"])
        mean = sum(value * (weight / total_weight)
                   for value, weight in zip(demand["values"], demand["weights"]))
    candidates = data["candidates"]
    placement = candidates["placement"]
    types = candidates.get("types")
    if types:
        capacity = estimate.m * sum(t["share"] * t["capacity_mbps"] for t in types)
        radii = [t["radius_m"] for t in types if t["share"] > 0]
    else:
        capacity = estimate.m * candidates["capacity_mbps"]
        radii = [candidates["radius_m"]]
    covered = None
    if placement["mode"] == "file":
        capacity = None
    elif placement["mode"] == "grid":
        area = data["area"]
        if "spacing_m" in placement:
            cols = max(1, math.ceil(area["width_m"] / placement["spacing_m"]))
            rows = max(1, math.ceil(area["height_m"] / placement["spacing_m"]))
        else:
            cols, rows = placement["cols"], placement["rows"]
        distance = math.hypot(area["width_m"] / cols, area["height_m"] / rows) / 2
        if min(radii) + 1e-9 >= distance:
            covered = True
        elif max(radii) + 1e-9 < distance:
            covered = False
    return QuickDiagnosis(mean, estimate.n * mean, capacity, covered)


def estimate_experiment(
    form: ExperimentForm, *, file_counts: Mapping[Path, int] | None = None,
) -> ExperimentEstimate:
    data = form.to_dict()
    variants = backend_api.scenario_variants(data, source_dir=form.source_dir)
    networks = tuple(_estimate(config, directory, file_counts or {})
                     for config, directory in variants)
    combinations = len(networks)
    instances = combinations * form.seed_count
    warnings = ()
    if any(algorithm.name == "exact" for algorithm in form.algorithms):
        warnings = (texts.EXACT_WARNING.format(m=max(n.m for n in networks)),)
    return ExperimentEstimate(combinations, instances, instances * len(form.algorithms),
                              networks, warnings)
