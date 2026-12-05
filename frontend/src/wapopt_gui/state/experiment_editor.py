"""Translate the experiment editor into the backend's experiment format."""

from __future__ import annotations

import copy
import math
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, DecimalException
from pathlib import Path
from typing import Any

from wapopt_gui import texts
from wapopt_gui.services import backend_api


PARAMETERS = {
    "none": None,
    "density": "users.count",
    "users": "users.count",
    "area": "area",
    "candidates": "candidates.placement",
    "spacing": "candidates.placement",
    "sigma": "users.distribution.sigma_m",
    "share": "users.distribution.cluster_share",
}


def _decimal(value: str) -> Decimal:
    try:
        number = Decimal(value.strip().replace(",", "."))
        if (not number.is_finite()
                or (not number.is_zero() and not -308 <= number.adjusted() <= 308)):
            raise ValueError(texts.UI["invalid_number"])
        return number
    except DecimalException as exc:
        raise ValueError(texts.UI["invalid_number"]) from exc


def generate_range(start: str, end: str, step: str) -> list[str]:
    """Generate an inclusive decimal range without accumulating floating point error."""
    first, last, increment = map(_decimal, (start, end, step))
    if increment <= 0 or first > last:
        raise ValueError(texts.UI["range_invalid"])
    try:
        if (last - first) / increment >= 10000:
            raise ValueError(texts.UI["range_too_large"])
        size = int((last - first) // increment) + 1
        return [format(first + i * increment, "f") for i in range(size)]
    except DecimalException as exc:
        raise ValueError(texts.UI["invalid_number"]) from exc


def _number(value: str, *, integer: bool = False) -> int | float:
    number = _decimal(value)
    if integer:
        if number.copy_abs() > sys.maxsize or number != number.to_integral_value():
            raise ValueError(texts.UI["invalid_number"])
        return int(number)
    result = float(number)
    if not math.isfinite(result):
        raise ValueError(texts.UI["invalid_number"])
    return result


def _values(parameter: str, values: list[str]) -> list[Any]:
    if not values:
        raise ValueError(texts.UI["values_required"])
    result = []
    for value in values:
        if parameter == "area":
            parts = re.split(r"\s*[x×]\s*", value.strip(), flags=re.IGNORECASE)
            if len(parts) != 2:
                raise ValueError(texts.UI["area_pair_invalid"])
            result.append({"width_m": _number(parts[0]), "height_m": _number(parts[1])})
        elif parameter == "density":
            result.append({"mode": "density", "density_per_100m2": _number(value)})
        elif parameter == "users":
            result.append({"mode": "fixed", "n": _number(value, integer=True)})
        elif parameter == "candidates":
            result.append({"mode": "random", "count": _number(value, integer=True)})
        elif parameter == "spacing":
            result.append({"mode": "grid", "spacing_m": _number(value)})
        else:
            number = _number(value)
            result.append(number / 100 if parameter == "share" else number)
    return result


@dataclass
class ExperimentEditor:
    name: str = field(default_factory=lambda: f"{date.today():%Y%m%d}_powtorzenia")
    parameter: str = "none"
    values: list[str] = field(default_factory=list)
    distributions: list[str] = field(default_factory=lambda: ["uniform"])
    seed_start: int = 0
    seed_count: int = 20
    algorithms: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {"greedy": {}} if "greedy" in backend_api.algorithm_names()
        else {}
    )
    time_limit_s: float | None = None

    def to_dict(self, scenario: dict[str, Any], *, source_dir: Path) -> dict[str, Any]:
        if self.parameter not in PARAMETERS:
            raise ValueError(texts.UI["parameter_invalid"])
        if (type(self.seed_count) is not int or not 1 <= self.seed_count <= 100):
            raise ValueError(texts.UI["repetitions_invalid"])
        if (not self.distributions or len(set(self.distributions)) != len(self.distributions)
                or any(d not in ("uniform", "clustered") for d in self.distributions)):
            raise ValueError(texts.UI["distributions_required"])
        if not self.algorithms:
            raise ValueError(texts.UI["algorithms_required"])
        base = copy.deepcopy(scenario)
        sweep: dict[str, list[Any]] = {}
        key = PARAMETERS[self.parameter]
        if key is not None:
            sweep[key] = _values(self.parameter, self.values)
        if (len(self.distributions) > 1
                or self.distributions[0] != base["users"]["distribution"]["mode"]):
            sweep["users.distribution.mode"] = self.distributions.copy()
        config = {
            "name": self.name, "base_scenario": base,
            "seeds": {"start": self.seed_start, "count": self.seed_count},
            "algorithms": [{"name": name, **({"params": copy.deepcopy(params)} if params else {})}
                           for name, params in self.algorithms.items()],
            "sweep": sweep, "time_limit_s": self.time_limit_s,
        }
        backend_api.validate_experiment(config, source_dir=source_dir)
        return config
