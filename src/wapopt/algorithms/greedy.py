"""Capacity-aware greedy candidate selection."""

import time
from fractions import Fraction

from wapopt.algorithms._common import deadline_for, expired, make_result
from wapopt.assignment import _fits
from wapopt.geometry import _coverage_matrix, _CoverageTimeout
from wapopt.instance import Instance
from wapopt.solution import AlgorithmParams, RunResult, Solution


def _construct(instance: Instance, params: AlgorithmParams, deadline: float | None
               ) -> tuple[str, Solution]:
    candidates = sorted(instance.candidates, key=lambda c: c.id)
    users = {u.id: u for u in instance.users}
    indices = {c.id: i for i, c in enumerate(instance.candidates)}
    user_indices = {u.id: i for i, u in enumerate(instance.users)}
    if expired(deadline):
        return "timeout", Solution([], {})
    try:
        coverage = _coverage_matrix(instance, deadline)
    except _CoverageTimeout:
        return "timeout", Solution([], {})
    remaining = set(users)
    active: list[str] = []
    assignment: dict[str, str] = {}
    while remaining:
        if expired(deadline):
            return "timeout", Solution(active, assignment)
        inactive = [c for c in candidates if c.id not in active]
        alternatives = {}
        for key in remaining:
            if expired(deadline):
                return "timeout", Solution(active, assignment)
            alternatives[key] = sum(
                1 for c in inactive if coverage[user_indices[key], indices[c.id]]
                and _fits([], users[key].demand_mbps, c.capacity_mbps))
        order = sorted(remaining, key=lambda key: (alternatives[key],
                                                   -users[key].demand_mbps, key))
        choices = []
        for candidate in inactive:
            if expired(deadline):
                return "timeout", Solution(active, assignment)
            selected = []
            demands = []
            for key in order:
                if expired(deadline):
                    return "timeout", Solution(active, assignment)
                demand = users[key].demand_mbps
                if (coverage[user_indices[key], indices[candidate.id]]
                        and _fits(demands, demand, candidate.capacity_mbps)):
                    selected.append(key)
                    demands.append(demand)
            total = sum((Fraction(value) for value in demands), Fraction())
            gain = len(selected) if params.criterion == "users" else total
            score = Fraction(gain) / Fraction(candidate.cost)
            if selected:
                choices.append((-score, -total, candidate.id, selected))
        if not choices:
            return "no_solution", Solution(active, assignment)
        _, _, key, selected = min(choices)
        active.append(key)
        assignment.update({user_id: key for user_id in selected})
        remaining.difference_update(selected)
    return ("timeout" if expired(deadline) else "feasible"), Solution(active, assignment)


def solve_greedy(instance: Instance, params: AlgorithmParams = AlgorithmParams()) -> RunResult:
    start = time.perf_counter()
    status, partial = _construct(instance, params, deadline_for(start, params))
    solution = partial if len(partial.assignment) == len(instance.users) else None
    return make_result(instance, "greedy", params, start, status, solution, {})
