"""Shared result construction and timing for algorithms."""

import time
from dataclasses import asdict
from typing import Any

from wapopt.instance import Instance
from wapopt.solution import AlgorithmParams, RunResult, Solution
from wapopt.validation import validate_solution


def deadline_for(start: float, params: AlgorithmParams) -> float | None:
    return None if params.time_limit_s is None else start + params.time_limit_s


def expired(deadline: float | None) -> bool:
    return deadline is not None and time.perf_counter() >= deadline


def make_result(instance: Instance, algorithm: str, params: AlgorithmParams, start: float,
                status: str, solution: Solution | None, stats: dict[str, Any]) -> RunResult:
    end = time.perf_counter()
    report = validate_solution(instance, solution)
    if solution is not None and not report.valid:
        stats = {**stats, "error": "Algorithm produced an invalid solution"}
        solution = None
        report = validate_solution(instance, None)
        status = "error"
    if (status != "error" and params.time_limit_s is not None
            and end >= start + params.time_limit_s):
        status = "timeout"
    return RunResult(instance.instance_id, algorithm, asdict(params), status, solution,
                     report.cost if solution is not None else None,
                     len(solution.active) if solution is not None else 0,
                     end - start, params.time_limit_s, report, stats)
