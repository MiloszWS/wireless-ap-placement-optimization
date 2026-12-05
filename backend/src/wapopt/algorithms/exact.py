"""Exact subset search with deterministic branch-and-bound."""

import time
from fractions import Fraction

from wapopt.algorithms._common import deadline_for, expired, make_result
from wapopt.assignment import assign_exact
from wapopt.geometry import TOLERANCE, _coverage_matrix, _CoverageTimeout
from wapopt.instance import Instance
from wapopt.solution import AlgorithmParams, RunResult, Solution


class _SubsetTimeout(Exception):
    pass


def _depth_first_subsets(candidates, deadline):
    """Visit each subset once; send true to skip its extensions.

    The yielded indices list is reused and must be copied if retained. The DFS
    stack, path, and exact path costs require O(m) enumeration memory.
    """
    costs = []
    for candidate in candidates:
        if expired(deadline):
            raise _SubsetTimeout
        costs.append(Fraction(candidate.cost))
    indices = []
    next_indices = [0]
    path_costs = [Fraction()]
    while next_indices:
        if expired(deadline):
            raise _SubsetTimeout
        prune = yield path_costs[-1], indices
        if prune:
            next_indices[-1] = len(candidates)
        while next_indices and next_indices[-1] == len(candidates):
            if expired(deadline):
                raise _SubsetTimeout
            next_indices.pop()
            path_costs.pop()
            if indices:
                indices.pop()
        if next_indices:
            i = next_indices[-1]
            next_indices[-1] += 1
            indices.append(i)
            next_indices.append(i + 1)
            path_costs.append(path_costs[-1] + costs[i])


def solve_exact(instance: Instance, params: AlgorithmParams = AlgorithmParams()) -> RunResult:
    start = time.perf_counter()
    deadline = deadline_for(start, params)
    stats = {"subsets_checked": 0, "subsets_pruned": 0, "assignment_nodes": 0,
             "unknown_subsets": 0}
    candidates = sorted(instance.candidates, key=lambda c: c.id)
    if params.max_candidates is not None and len(candidates) > params.max_candidates:
        stats["error"] = f"Candidate count exceeds max_candidates ({params.max_candidates})"
        return make_result(instance, "exact", params, start, "error", None, stats)
    if expired(deadline):
        return make_result(instance, "exact", params, start, "timeout", None, stats)
    try:
        coverage = _coverage_matrix(instance, deadline)
    except _CoverageTimeout:
        return make_result(instance, "exact", params, start, "timeout", None, stats)
    original_index = {c.id: i for i, c in enumerate(instance.candidates)}
    best_key = None
    solution = None
    best_unknown = None
    subsets = _depth_first_subsets(candidates, deadline)
    prune = None
    while True:
        if expired(deadline):
            return make_result(instance, "exact", params, start, "timeout", solution, stats)
        try:
            cost, indices = subsets.send(prune)
        except _SubsetTimeout:
            return make_result(instance, "exact", params, start, "timeout", solution, stats)
        except StopIteration:
            break
        stats["subsets_checked"] += 1
        # Every extension has nondecreasing cost and strictly greater size.
        if best_key is not None and (cost, len(indices), indices) >= best_key:
            stats["subsets_pruned"] += 1
            prune = True
            continue
        prune = False
        necessary = True
        for i, user in enumerate(instance.users):
            if expired(deadline):
                return make_result(instance, "exact", params, start, "timeout",
                                   solution, stats)
            if not any(coverage[i, original_index[candidates[j].id]]
                       and Fraction(user.demand_mbps)
                       <= Fraction(candidates[j].capacity_mbps) + Fraction(TOLERANCE)
                       for j in indices):
                necessary = False
                break
        if necessary:
            demand = sum((Fraction(u.demand_mbps) for u in instance.users), Fraction())
            capacity = sum((Fraction(candidates[j].capacity_mbps) + Fraction(TOLERANCE)
                            for j in indices), Fraction())
            necessary = demand <= capacity
        if not necessary:
            stats["subsets_pruned"] += 1
        else:
            assignment = assign_exact(instance, frozenset(candidates[j].id for j in indices),
                                      node_limit=params.node_limit, deadline=deadline)
            stats["assignment_nodes"] += assignment.nodes
            if assignment.status == "feasible":
                best_key = (cost, len(indices), indices.copy())
                solution = Solution([candidates[j].id for j in indices],
                                    assignment.assignment)
                prune = True
            elif assignment.status == "unknown":
                stats["unknown_subsets"] += 1
                if best_unknown is None or (cost, len(indices), indices) < best_unknown:
                    best_unknown = (cost, len(indices), indices.copy())
        if best_key is not None and cost == best_key[0] and len(indices) >= best_key[1]:
            prune = True
    if expired(deadline):
        status = "timeout"
    elif solution is not None:
        # "optimal" certifies cost; an equal-cost unknown may still win a tie.
        status = ("feasible" if best_unknown is not None and best_unknown[0] < best_key[0]
                  else "optimal")
    else:
        status = "no_solution" if best_unknown is not None else "infeasible"
    return make_result(instance, "exact", params, start, status, solution, stats)
