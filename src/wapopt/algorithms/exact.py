"""Cost-ordered exact subset enumeration."""

import heapq
import time
from fractions import Fraction

from wapopt.algorithms._common import deadline_for, expired, make_result
from wapopt.assignment import assign_exact
from wapopt.geometry import TOLERANCE, _coverage_matrix, _CoverageTimeout
from wapopt.instance import Instance
from wapopt.solution import AlgorithmParams, RunResult, Solution


def solve_exact(instance: Instance, params: AlgorithmParams = AlgorithmParams()) -> RunResult:
    start = time.perf_counter()
    deadline = deadline_for(start, params)
    stats = {"subsets_checked": 0, "subsets_pruned": 0, "assignment_nodes": 0,
             "unknown_subsets": 0}
    candidates = sorted(instance.candidates, key=lambda c: c.id)
    if len(candidates) > params.max_candidates:
        stats["error"] = f"Candidate count exceeds max_candidates ({params.max_candidates})"
        return make_result(instance, "exact", params, start, "error", None, stats)
    if expired(deadline):
        return make_result(instance, "exact", params, start, "timeout", None, stats)
    try:
        coverage = _coverage_matrix(instance, deadline)
    except _CoverageTimeout:
        return make_result(instance, "exact", params, start, "timeout", None, stats)
    original_index = {c.id: i for i, c in enumerate(instance.candidates)}
    # Children add only larger indices, so each subset appears exactly once.
    heap = [(Fraction(), 0, (), ())]
    cheapest_unknown = None
    while heap:
        if expired(deadline):
            return make_result(instance, "exact", params, start, "timeout", None, stats)
        cost, _, _, indices = heapq.heappop(heap)
        active = [candidates[i] for i in indices]
        stats["subsets_checked"] += 1
        necessary = True
        for i, user in enumerate(instance.users):
            if expired(deadline):
                return make_result(instance, "exact", params, start, "timeout", None, stats)
            if not any(coverage[i, original_index[c.id]]
                       and Fraction(user.demand_mbps)
                       <= Fraction(c.capacity_mbps) + Fraction(TOLERANCE) for c in active):
                necessary = False
                break
        if necessary:
            demand = sum((Fraction(u.demand_mbps) for u in instance.users), Fraction())
            capacity = sum((Fraction(c.capacity_mbps) + Fraction(TOLERANCE)
                            for c in active), Fraction())
            necessary = demand <= capacity
        if not necessary:
            stats["subsets_pruned"] += 1
        else:
            assignment = assign_exact(instance, frozenset(c.id for c in active),
                                      node_limit=params.node_limit, deadline=deadline)
            stats["assignment_nodes"] += assignment.nodes
            if assignment.status == "feasible":
                solution = Solution([c.id for c in active], assignment.assignment)
                status = ("timeout" if expired(deadline) else
                          "feasible" if cheapest_unknown is not None
                          and cheapest_unknown < cost else "optimal")
                return make_result(instance, "exact", params, start, status, solution, stats)
            if assignment.status == "unknown":
                stats["unknown_subsets"] += 1
                if cheapest_unknown is None:
                    cheapest_unknown = cost
        for i in range(indices[-1] + 1 if indices else 0, len(candidates)):
            if expired(deadline):
                return make_result(instance, "exact", params, start, "timeout", None, stats)
            child = (*indices, i)
            ids = tuple(candidates[j].id for j in child)
            child_cost = cost + Fraction(candidates[i].cost)
            heapq.heappush(heap, (child_cost, len(child), ids, child))
    status = "timeout" if expired(deadline) else (
        "no_solution" if stats["unknown_subsets"] else "infeasible")
    return make_result(instance, "exact", params, start, status, None, stats)
