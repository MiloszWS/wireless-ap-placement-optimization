"""Independent solution validation."""

from __future__ import annotations

from collections import Counter
from fractions import Fraction

from wapopt.geometry import TOLERANCE
from wapopt.instance import Instance
from wapopt.solution import Solution, ValidationReport, _finite_sum


def validate_solution(instance: Instance, solution: Solution | None) -> ValidationReport:
    """Check all constraints, including identifiers, without using algorithm code."""
    users = {u.id: u for u in instance.users}
    candidates = {c.id: c for c in instance.candidates}
    if solution is None:
        return ValidationReport(False, 0.0, sorted(users), [], [], [], {}, {})
    if (not isinstance(solution, Solution) or not isinstance(solution.active, list)
            or not isinstance(solution.assignment, dict)
            or any(not isinstance(x, str) for x in solution.active)
            or any(not isinstance(k, str) or not isinstance(v, str)
                   for k, v in solution.assignment.items())):
        raise ValueError("solution must contain a list and a mapping of string IDs")

    active = set(solution.active)
    duplicates = {key for key, count in Counter(solution.active).items() if count > 1}
    unknown = ((active - candidates.keys()) | (solution.assignment.keys() - users.keys())
               | (set(solution.assignment.values()) - candidates.keys()))
    known_active = active & candidates.keys()
    loads: dict[str, list[float]] = {key: [] for key in sorted(known_active)}
    inactive, out_of_range = [], []
    for user_id, candidate_id in sorted(solution.assignment.items()):
        if user_id not in users or candidate_id not in candidates:
            continue
        if candidate_id not in known_active:
            inactive.append(user_id)
        else:
            loads[candidate_id].append(users[user_id].demand_mbps)
        user, candidate = users[user_id], candidates[candidate_id]
        dx = Fraction(user.x_m) - Fraction(candidate.x_m)
        dy = Fraction(user.y_m) - Fraction(candidate.y_m)
        limit = Fraction(candidate.radius_m) + Fraction(TOLERANCE)
        if dx * dx + dy * dy > limit * limit:
            out_of_range.append(user_id)
    sums = {key: _finite_sum(values) for key, values in loads.items()}
    overloaded = {
        key: _finite_sum((*values, -candidates[key].capacity_mbps))
        for key, values in loads.items()
        if sum((Fraction(value) for value in values), Fraction())
        > Fraction(candidates[key].capacity_mbps) + Fraction(TOLERANCE)
    }
    unassigned = sorted(users.keys() - solution.assignment.keys())
    problems = sorted(duplicates | unknown)
    valid = not (unassigned or problems or inactive or out_of_range or overloaded)
    return ValidationReport(valid, _finite_sum(candidates[key].cost for key in known_active),
                            unassigned, problems, inactive, out_of_range, overloaded, sums)
