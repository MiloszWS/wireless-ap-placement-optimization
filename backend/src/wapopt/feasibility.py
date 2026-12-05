"""Necessary (not sufficient) feasibility conditions."""

from fractions import Fraction

from wapopt.geometry import TOLERANCE, coverage_matrix
from wapopt.instance import Instance


def feasibility_precheck(instance: Instance) -> dict[str, str]:
    """Return infeasible with a reason, or unknown if both conditions hold."""
    coverage = coverage_matrix(instance)
    for i, user in enumerate(instance.users):
        if not any(coverage[i, j] and Fraction(candidate.capacity_mbps) + Fraction(TOLERANCE)
                   >= Fraction(user.demand_mbps)
                   for j, candidate in enumerate(instance.candidates)):
            return {"status": "infeasible",
                    "reason": f"User {user.id} has no reachable candidate with enough capacity"}
    demand = sum((Fraction(u.demand_mbps) for u in instance.users), Fraction())
    capacity = sum((Fraction(c.capacity_mbps) + Fraction(TOLERANCE)
                    for c in instance.candidates), Fraction())
    if demand > capacity:
        return {"status": "infeasible", "reason": "Total demand exceeds total capacity"}
    return {"status": "unknown"}
