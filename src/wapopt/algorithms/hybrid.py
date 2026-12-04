"""Greedy construction with repair and cost-reducing local search."""

import itertools
import heapq
import time
from fractions import Fraction

from wapopt.algorithms._common import deadline_for, expired, make_result
from wapopt.algorithms.greedy import _construct
from wapopt.assignment import assign_exact
from wapopt.geometry import _coverage_matrix, _CoverageTimeout
from wapopt.instance import Instance
from wapopt.solution import AlgorithmParams, RunResult, Solution
from wapopt.validation import validate_solution


def solve_hybrid(instance: Instance, params: AlgorithmParams = AlgorithmParams()) -> RunResult:
    start = time.perf_counter()
    deadline = deadline_for(start, params)
    stats = {"iterations": 0, "pair_moves": 0, "assignment_nodes": 0,
             "unknown_assignments": 0, "start_cost": None}
    status, partial = _construct(instance, params, deadline)
    candidates = {c.id: c for c in instance.candidates}
    solution = partial if len(partial.assignment) == len(instance.users) else None

    def attempt(active: set[str]) -> Solution | None:
        result = assign_exact(instance, frozenset(active), node_limit=params.node_limit,
                              deadline=deadline)
        stats["assignment_nodes"] += result.nodes
        if result.status == "unknown":
            stats["unknown_assignments"] += 1
        if result.status == "feasible":
            return Solution(sorted(active), result.assignment)
        return None

    if solution is None and status != "timeout":
        active = set(partial.active)
        solution = attempt(active)
        if solution is None and not expired(deadline):
            unassigned = {u.id for u in instance.users} - partial.assignment.keys()
            try:
                matrix = _coverage_matrix(instance, deadline)
            except _CoverageTimeout:
                return make_result(instance, "hybrid", params, start, "timeout", None, stats)
            user_indices = {u.id: i for i, u in enumerate(instance.users)}
            candidate_indices = {c.id: i for i, c in enumerate(instance.candidates)}
            repair = sorted((c for c in instance.candidates if c.id not in active
                             and any(matrix[user_indices[u], candidate_indices[c.id]]
                                     for u in unassigned)), key=lambda c: (c.cost, c.id))
            for candidate in repair:
                if expired(deadline):
                    break
                active.add(candidate.id)
                solution = attempt(active)
                if solution is not None:
                    break
    if solution is None:
        status = "timeout" if expired(deadline) or status == "timeout" else "no_solution"
        return make_result(instance, "hybrid", params, start, status, None, stats)

    stats["start_cost"] = validate_solution(instance, solution).cost
    while stats["iterations"] < params.max_iterations and not expired(deadline):
        stats["iterations"] += 1
        active = set(solution.active)
        current_cost = sum((Fraction(candidates[key].cost) for key in active), Fraction())
        loads = {key: Fraction() for key in active}
        for user in instance.users:
            loads[solution.assignment[user.id]] += Fraction(user.demand_mbps)
        removal_order = sorted(active, key=lambda key: (-candidates[key].cost,
                                                        loads[key], key))
        improved = False
        for key in removal_order:
            if expired(deadline):
                break
            new_cost = current_cost - Fraction(candidates[key].cost)
            if new_cost >= current_cost:
                continue
            replacement = attempt(active - {key})
            if replacement is not None:
                solution = replacement
                improved = True
                break
        if improved:
            continue
        def nearby_pairs():
            for pair in itertools.combinations(sorted(active), 2):
                if expired(deadline):
                    break
                first, second = (candidates[key] for key in pair)
                dx = Fraction(first.x_m) - Fraction(second.x_m)
                dy = Fraction(first.y_m) - Fraction(second.y_m)
                yield dx * dx + dy * dy, pair

        pairs = heapq.nsmallest(params.max_pair_moves, nearby_pairs())
        inactive = sorted(set(candidates) - active)
        for _, (first, second) in pairs:
            if expired(deadline):
                break
            stats["pair_moves"] += 1
            for added in inactive:
                if expired(deadline):
                    break
                new_active = (active - {first, second}) | {added}
                new_cost = sum((Fraction(candidates[key].cost) for key in new_active),
                               Fraction())
                if new_cost >= current_cost:
                    continue
                replacement = attempt(new_active)
                if replacement is not None:
                    solution = replacement
                    improved = True
                    break
            if improved:
                break
        if not improved:
            break
    status = "timeout" if expired(deadline) or status == "timeout" else "feasible"
    return make_result(instance, "hybrid", params, start, status, solution, stats)
