"""Exact and heuristic assignment for a fixed set of active candidates."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from fractions import Fraction

from wapopt.geometry import TOLERANCE, _coverage_matrix, _CoverageTimeout
from wapopt.instance import Instance


@dataclass(frozen=True)
class AssignmentResult:
    status: str
    assignment: dict[str, str]
    nodes: int = 0


class _DeadlineExpired(Exception):
    pass


def _fits(loads: list[float], demand: float, capacity: float) -> bool:
    return (sum((Fraction(value) for value in loads), Fraction()) + Fraction(demand)
            <= Fraction(capacity) + Fraction(TOLERANCE))


def _prepare(instance: Instance, active: frozenset[str], deadline: float | None = None):
    ids = {c.id for c in instance.candidates}
    if not isinstance(active, frozenset) or not all(isinstance(x, str) for x in active):
        raise ValueError("active must be a frozenset of candidate IDs")
    if not active <= ids:
        raise ValueError("active contains unknown candidate IDs")
    candidates = sorted((c for c in instance.candidates if c.id in active), key=lambda c: c.id)
    indices = {c.id: j for j, c in enumerate(instance.candidates)}
    try:
        coverage = _coverage_matrix(instance, deadline)
    except _CoverageTimeout as exc:
        raise _DeadlineExpired from exc
    options = {}
    for i, user in enumerate(instance.users):
        if deadline is not None and time.perf_counter() >= deadline:
            raise _DeadlineExpired
        options[user.id] = [c.id for c in candidates if coverage[i, indices[c.id]]]
    return candidates, options


def assign_exact(instance: Instance, active: frozenset[str], *,
                 node_limit: int | None = None, deadline: float | None = None
                 ) -> AssignmentResult:
    """Search all assignments; exhausted limits produce unknown, not infeasible."""
    if node_limit is not None and (type(node_limit) is not int or node_limit < 0):
        raise ValueError("node_limit must be a nonnegative integer or None")
    if deadline is not None:
        try:
            valid_deadline = (not isinstance(deadline, bool)
                              and isinstance(deadline, (int, float))
                              and math.isfinite(deadline))
        except OverflowError:
            valid_deadline = False
        if not valid_deadline:
            raise ValueError("deadline must be a finite perf_counter value or None")
    if deadline is not None and time.perf_counter() >= deadline:
        return AssignmentResult("unknown", {})
    try:
        candidates, options = _prepare(instance, active, deadline)
    except _DeadlineExpired:
        return AssignmentResult("unknown", {})
    users = {u.id: u for u in instance.users}
    capacities = {c.id: c.capacity_mbps for c in candidates}
    nodes = 0
    # Each stack entry owns its assignment and loads, avoiding recursion depth limits.
    stack = [({}, {c.id: [] for c in candidates})]
    while stack:
        if ((deadline is not None and time.perf_counter() >= deadline)
                or (node_limit is not None and nodes >= node_limit)):
            return AssignmentResult("unknown", {}, nodes)
        assigned, loads = stack.pop()
        nodes += 1
        if len(assigned) == len(users):
            return AssignmentResult("feasible", assigned, nodes)
        remaining = [u for u in users.values() if u.id not in assigned]
        available = {}
        for user in remaining:
            if deadline is not None and time.perf_counter() >= deadline:
                return AssignmentResult("unknown", {}, nodes)
            available[user.id] = [
                key for key in options[user.id]
                if _fits(loads[key], user.demand_mbps, capacities[key])
            ]
        if any(not available[u.id] for u in remaining):
            continue
        demand = sum((Fraction(u.demand_mbps) for u in remaining), Fraction())
        spare = sum((Fraction(capacities[key]) + Fraction(TOLERANCE)
                     - sum((Fraction(value) for value in loads[key]), Fraction())
                     for key in capacities), Fraction())
        if demand > spare:
            continue
        user = min(remaining, key=lambda u: (len(available[u.id]), -u.demand_mbps, u.id))
        for key in reversed(available[user.id]):
            next_assigned = {**assigned, user.id: key}
            next_loads = {**loads, key: [*loads[key], user.demand_mbps]}
            stack.append((next_assigned, next_loads))
    return AssignmentResult("infeasible", {}, nodes)


def assign_greedy(instance: Instance, active: frozenset[str]) -> AssignmentResult:
    """Make a deterministic partial assignment; failure does not prove infeasibility."""
    candidates, options = _prepare(instance, active)
    capacities = {c.id: c.capacity_mbps for c in candidates}
    loads: dict[str, list[float]] = {c.id: [] for c in candidates}
    assignment: dict[str, str] = {}
    users = sorted(instance.users,
                   key=lambda u: (len(options[u.id]), -u.demand_mbps, u.id))
    for user in users:
        for key in options[user.id]:
            if _fits(loads[key], user.demand_mbps, capacities[key]):
                loads[key].append(user.demand_mbps)
                assignment[user.id] = key
                break
    return AssignmentResult("feasible" if len(assignment) == len(users) else "unknown",
                            assignment)
