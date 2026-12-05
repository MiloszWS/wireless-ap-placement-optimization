"""Solution and algorithm result models."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable

from wapopt._io import atomic_text_write


def _finite_sum(values: Iterable[float | int]) -> float | int:
    total = sum((Fraction(value) for value in values), Fraction())
    if total.denominator == 1:
        return total.numerator
    try:
        return float(total)
    except OverflowError:
        return round(total)


@dataclass(frozen=True)
class Solution:
    active: list[str]
    assignment: dict[str, str]


@dataclass(frozen=True)
class ValidationReport:
    valid: bool
    cost: float | int
    unassigned: list[str]
    duplicate_or_unknown_ids: list[str]
    inactive_assignments: list[str]
    out_of_range: list[str]
    overloaded: dict[str, float | int]
    loads_mbps: dict[str, float | int]


@dataclass(frozen=True)
class AlgorithmParams:
    time_limit_s: float | None = None
    node_limit: int | None = None
    max_candidates: int | None = None
    criterion: str = "users"
    max_iterations: int = 1000
    max_pair_moves: int = 1000

    def __post_init__(self) -> None:
        for name in ("node_limit", "max_candidates", "max_iterations", "max_pair_moves"):
            value = getattr(self, name)
            if value is None and name in ("node_limit", "max_candidates"):
                continue
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        if self.time_limit_s is not None:
            try:
                valid_time = (not isinstance(self.time_limit_s, bool)
                              and isinstance(self.time_limit_s, (int, float))
                              and math.isfinite(self.time_limit_s)
                              and self.time_limit_s >= 0)
            except OverflowError:
                valid_time = False
            if not valid_time:
                raise ValueError("time_limit_s must be a nonnegative finite number")
        if self.criterion not in ("users", "demand"):
            raise ValueError("criterion must be 'users' or 'demand'")


@dataclass(frozen=True)
class RunResult:
    instance_id: str
    algorithm: str
    params: dict[str, Any]
    status: str
    solution: Solution | None
    cost: float | int | None
    n_active: int
    runtime_s: float
    time_limit_s: float | None
    validation: ValidationReport
    stats: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def save_run_result(result: RunResult, path: Path) -> None:
    """Write a run and its independent validation report as UTF-8 JSON."""
    text = json.dumps(result.to_dict(), indent=2, ensure_ascii=False,
                      allow_nan=False) + "\n"
    atomic_text_write(Path(path), lambda stream: stream.write(text))
