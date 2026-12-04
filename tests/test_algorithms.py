import itertools
import json
import math
from dataclasses import replace

import numpy as np
import pytest

from wapopt.algorithms import ALGORITHMS, solve_exact, solve_greedy, solve_hybrid
from wapopt.assignment import AssignmentResult, assign_exact
from wapopt.instance import Area, Candidate, Instance, User
from wapopt.solution import AlgorithmParams, Solution, save_run_result
from wapopt.validation import validate_solution


def network(user_data, candidate_data):
    users = [User(f"u{i}", x, 0, demand) for i, (x, demand) in enumerate(user_data)]
    candidates = [Candidate(f"s{i}", x, 0, radius, capacity, cost)
                  for i, (x, radius, capacity, cost) in enumerate(candidate_data)]
    return Instance(1, "manual", Area(100, 100), users, candidates, {})


def independently_find_cost(instance):
    candidates = instance.candidates
    valid_costs = []
    for mask in itertools.product((False, True), repeat=len(candidates)):
        active = [c.id for c, selected in zip(candidates, mask) if selected]
        for choices in itertools.product(active, repeat=len(instance.users)):
            solution = Solution(active, dict(zip((u.id for u in instance.users), choices)))
            if validate_solution(instance, solution).valid:
                valid_costs.append(math.fsum(c.cost for c, selected in zip(candidates, mask)
                                             if selected))
                break
    return min(valid_costs, default=None)


def test_known_optimum_cost_and_order():
    instance = network([(0, 3), (10, 4)], [(0, 1, 10, 2), (10, 1, 10, 2),
                                           (5, 6, 10, 3), (5, 6, 10, 3)])
    result = solve_exact(instance)
    assert result.status == "optimal"
    assert result.cost == 3 and result.solution.active == ["s2"]
    assert result.validation.valid and result.stats["subsets_pruned"] > 0
    assert result.stats["subsets_checked"] > 0 and result.stats["assignment_nodes"] > 0


def test_known_infeasibility_and_unknown_never_claimed_infeasible():
    instance = network([(0, 6)] * 3, [(0, 1, 10, 1)] * 2)
    result = solve_exact(instance)
    assert result.status == "infeasible" and result.solution is None
    assert not result.validation.valid and result.validation.unassigned == ["u0", "u1", "u2"]
    limited = solve_exact(instance, AlgorithmParams(node_limit=0))
    assert limited.status == "no_solution" and limited.stats["unknown_subsets"] == 1
    assert limited.solution is None and not limited.validation.valid


def test_cheaper_unknown_subsets_prevent_optimal_claim(monkeypatch):
    import wapopt.algorithms.exact as module

    instance = network([(0, 1)], [(0, 1, 2, 1), (0, 1, 2, 2)])
    real = module.assign_exact

    def limited(instance, active, **kwargs):
        if active == frozenset({"s0"}):
            return AssignmentResult("unknown", {}, 5)
        return real(instance, active, **kwargs)

    monkeypatch.setattr(module, "assign_exact", limited)
    result = solve_exact(instance)
    assert result.status == "feasible" and result.cost == 2
    assert result.stats["unknown_subsets"] == 1
    assert result.stats["assignment_nodes"] >= 5


def test_exact_keeps_valid_incumbent_on_timeout(monkeypatch):
    import wapopt.algorithms.exact as module

    instance = network([(0, 1)], [(0, 1, 2, 1)])
    real_assign = module.assign_exact
    timed_out = False

    def finish_at_deadline(instance, active, **kwargs):
        nonlocal timed_out
        result = real_assign(instance, active, **kwargs)
        timed_out = result.status == "feasible"
        return result

    monkeypatch.setattr(module, "assign_exact", finish_at_deadline)
    monkeypatch.setattr(module, "expired", lambda deadline: timed_out)
    result = solve_exact(instance, AlgorithmParams(time_limit_s=10))
    assert result.status == "timeout" and result.solution is not None
    assert result.validation.valid and result.cost == 1


def test_exact_per_ap_capacity_tolerance():
    instance = network([(0, 1 + 0.75e-9)] * 2, [(0, 1, 1, 1)] * 2)
    result = solve_exact(instance)
    assert result.status == "optimal" and result.cost == 2 and result.validation.valid


def test_large_finite_demands_do_not_overflow_capacity_checks():
    instance = network([(0, 9e307)] * 2, [(0, 1, 1e308, 1)] * 2)
    for solve in ALGORITHMS.values():
        result = solve(instance)
        assert result.solution is not None and result.validation.valid
        assert result.cost == 2
        json.dumps(result.to_dict(), allow_nan=False)


def test_large_finite_costs_remain_serializable():
    instance = network([(0, 1)] * 2, [(0, 1, 1, 1e308)] * 2)
    for solve in ALGORITHMS.values():
        result = solve(instance)
        assert result.solution is not None and result.validation.valid
        assert result.cost == 2 * int(1e308)
        json.dumps(result.to_dict(), allow_nan=False)


@pytest.mark.parametrize("algorithm", [solve_exact, solve_greedy, solve_hybrid])
def test_timeout_and_reports_are_json_serializable(algorithm, tmp_path):
    instance = network([(0, 1), (1, 2)], [(0, 3, 5, 1)])
    result = algorithm(instance, AlgorithmParams(time_limit_s=0))
    assert result.status == "timeout"
    assert result.runtime_s >= 0 and result.time_limit_s == 0
    assert result.solution is None and result.cost is None
    assert not result.validation.valid and result.validation.unassigned == ["u0", "u1"]
    json.dumps(result.to_dict(), allow_nan=False)
    path = tmp_path / "run.json"
    save_run_result(result, path)
    assert json.loads(path.read_text(encoding="utf-8")) == result.to_dict()


def test_max_candidates_guard():
    instance = network([(0, 1)], [(0, 1, 1, 1)] * 3)
    result = solve_exact(instance, AlgorithmParams(max_candidates=2))
    assert result.status == "error" and "max_candidates" in result.stats["error"]
    assert result.stats["subsets_checked"] == 0 and not result.validation.valid


def test_greedy_no_solution_is_not_infeasibility():
    instance = network([(0, 2)], [(0, 1, 1, 1)])
    for solve in (solve_greedy, solve_hybrid):
        result = solve(instance)
        assert result.status == "no_solution" and result.solution is None
        assert not result.validation.valid and result.validation.unassigned == ["u0"]


def test_hybrid_repair_greedy_failure():
    instance = network([(8, 1), (5, 5), (9, 3), (1, 6), (1, 6), (1, 5), (4, 6)],
                       [(1, 2, 6, 3), (3, 5, 10, 2), (3, 3, 4, 1),
                        (9, 6, 13, 1), (1, 6, 5, 4), (3, 6, 4, 2)])
    assert solve_greedy(instance).status == "no_solution"
    result = solve_hybrid(instance)
    assert result.status == "feasible" and result.validation.valid
    assert result.cost <= result.stats["start_cost"]
    limited = solve_hybrid(instance, AlgorithmParams(node_limit=0))
    assert limited.status == "no_solution" and limited.stats["unknown_assignments"] > 0
    assert not limited.validation.valid


def test_hybrid_repair_can_reassign_without_adding_ap():
    instance = network([(3, 6), (2, 2), (7, 1), (9, 5),
                        (0, 5), (3, 7), (0, 1), (3, 3)],
                       [(7, 3, 6, 5), (1, 8, 5, 1), (0, 3, 5, 2),
                        (0, 6, 9, 5), (7, 7, 7, 5)])
    assert solve_greedy(instance).status == "no_solution"
    result = solve_hybrid(instance)
    assert result.status == "feasible" and result.validation.valid


def test_hybrid_remove_and_never_worsen():
    instance = network([(7, 4), (7, 3), (8, 1), (0, 6), (8, 6)],
                       [(7, 1, 11, 4), (0, 1, 7, 5), (9, 4, 9, 3),
                        (6, 7, 11, 2), (6, 1, 7, 1)])
    greedy = solve_greedy(instance)
    hybrid = solve_hybrid(instance)
    assert greedy.cost == hybrid.stats["start_cost"] == 6
    assert hybrid.cost == 5 and hybrid.validation.valid
    stopped = solve_hybrid(instance, AlgorithmParams(max_iterations=0))
    assert stopped.cost == greedy.cost and stopped.stats["iterations"] == 0


def test_hybrid_two_to_one_and_pair_bound():
    instance = network([(7, 4), (9, 7), (6, 1), (8, 2),
                        (2, 2), (2, 7), (4, 1), (2, 3)],
                       [(3, 8, 14, 4), (11, 3, 6, 2), (1, 8, 7, 3),
                        (2, 8, 6, 4), (11, 5, 14, 6)])
    greedy = solve_greedy(instance)
    assert greedy.cost == 13
    for key in greedy.solution.active:
        active = frozenset(set(greedy.solution.active) - {key})
        assert assign_exact(instance, active).status == "infeasible"
    blocked = solve_hybrid(instance, AlgorithmParams(max_pair_moves=0))
    assert blocked.cost == 13 and blocked.stats["pair_moves"] == 0
    hybrid = solve_hybrid(instance)
    assert hybrid.cost == 10 and hybrid.validation.valid and hybrid.stats["pair_moves"] > 0


def test_greedy_criterion_ties_and_capacity():
    instance = network([(0, 6), (0, 3), (0, 2)],
                       [(0, 1, 6, 1), (0, 1, 6, 1), (0, 1, 3, 1)])
    users = solve_greedy(instance)
    demand = solve_greedy(instance, AlgorithmParams(criterion="demand"))
    assert users.solution.active[0] == "s0"
    assert demand.solution.active[0] == "s0"
    assert users.validation.valid and demand.validation.valid
    assert users.validation.loads_mbps["s0"] <= 6 + 1e-9


def test_greedy_demand_criterion_changes_selection():
    instance = network([(0, 8), (0, 1), (0, 1), (0, 1)],
                       [(0, 1, 3, 1), (0, 1, 8, 1)])
    users = solve_greedy(instance)
    demand = solve_greedy(instance, AlgorithmParams(criterion="demand"))
    assert users.solution.active[0] == "s0"
    assert demand.solution.active[0] == "s1"
    assert users.validation.valid and demand.validation.valid


def test_greedy_compares_extreme_ratios_without_overflow():
    instance = network([(0, 1)], [(0, 1, 1, 2e-320), (0, 1, 1, 1e-320)])
    result = solve_greedy(instance)
    assert result.solution.active == ["s1"] and result.validation.valid


def test_random_small_instances_against_independent_enumeration():
    rng = np.random.default_rng(20261204)
    for _ in range(45):
        instance = network([(int(rng.integers(0, 6)), int(rng.integers(1, 5)))
                            for _ in range(3)],
                           [(int(rng.integers(0, 6)), int(rng.integers(1, 7)),
                             int(rng.integers(2, 9)), int(rng.integers(1, 5)))
                            for _ in range(4)])
        optimum = independently_find_cost(instance)
        exact = solve_exact(instance)
        assert exact.cost == optimum
        assert exact.status == ("optimal" if optimum is not None else "infeasible")
        greedy, hybrid = solve_greedy(instance), solve_hybrid(instance)
        for result in (exact, greedy, hybrid):
            assert result.validation == validate_solution(instance, result.solution)
            assert result.validation.valid == (result.solution is not None)
            json.dumps(result.to_dict(), allow_nan=False)
        if greedy.solution is not None:
            assert hybrid.solution is not None and hybrid.cost <= greedy.cost


def test_empty_instance_and_registry():
    instance = network([], [])
    for name, solve in ALGORITHMS.items():
        result = solve(instance, AlgorithmParams())
        assert result.algorithm == name and result.solution == Solution([], {})
        assert result.validation.valid and result.cost == 0
    assert set(ALGORITHMS) == {"exact", "greedy", "hybrid"}


@pytest.mark.parametrize("kwargs", [
    {"node_limit": -1}, {"node_limit": True}, {"max_candidates": 1.5},
    {"max_iterations": -1}, {"max_pair_moves": -1}, {"time_limit_s": -1},
    {"time_limit_s": float("inf")}, {"time_limit_s": 10**400}, {"criterion": "wrong"},
])
def test_invalid_algorithm_parameters(kwargs):
    with pytest.raises(ValueError):
        AlgorithmParams(**kwargs)


def test_candidate_order_does_not_change_results():
    instance = network([(0, 1), (5, 2)], [(0, 5, 3, 1), (0, 5, 3, 1)])
    reversed_instance = replace(instance, candidates=list(reversed(instance.candidates)))
    for solve in ALGORITHMS.values():
        first, second = solve(instance), solve(reversed_instance)
        assert first.solution == second.solution
        assert first.status == second.status
