import itertools
import random
import tracemalloc
from dataclasses import replace
from fractions import Fraction

import pytest

import wapopt.algorithms.exact as exact_module
from wapopt.algorithms import solve_exact
from wapopt.assignment import AssignmentResult, assign_exact
from wapopt.instance import Area, Candidate, Instance, User
from wapopt.solution import AlgorithmParams, Solution
from wapopt.validation import validate_solution


def network(costs):
    candidates = [Candidate(f"s{i:04}", 0, 0, 1, 2, cost)
                  for i, cost in enumerate(costs)]
    return Instance(1, "manual", Area(10, 10), [User("u0", 0, 0, 1)],
                    candidates, {})


def test_default_and_explicit_candidate_limits():
    instance = network([1] * 30)
    for params in (AlgorithmParams(), AlgorithmParams(max_candidates=None,
                                                       time_limit_s=None)):
        result = solve_exact(instance, params)
        assert result.status == "optimal" and result.solution.active == ["s0000"]
        assert result.params["max_candidates"] is None and result.time_limit_s is None
    result = solve_exact(instance, AlgorithmParams(max_candidates=29))
    assert result.status == "error" and "max_candidates" in result.stats["error"]
    assert result.stats["subsets_checked"] == 0
    assert solve_exact(instance, AlgorithmParams(max_candidates=0)).status == "error"
    assert solve_exact(instance, AlgorithmParams(max_candidates=30)).status == "optimal"
    for invalid in (-1, True, 1.5):
        with pytest.raises(ValueError):
            AlgorithmParams(max_candidates=invalid)


@pytest.mark.parametrize("costs", [
    [1, 1, 1, 1], [3, 1, 2, 1], [0.5, 0.25, 0.75, 0.25],
    [2**53 + 1, 2**53, 0.5, 1], [0, 0, 1, 1],
])
def test_subset_dfs_visits_each_subset_once(costs):
    candidates = network(costs).candidates
    reference = set()
    for size in range(len(costs) + 1):
        for indices in itertools.combinations(range(len(costs)), size):
            cost = sum((Fraction(costs[i]) for i in indices), Fraction())
            reference.add((cost, indices))
    visited = [(cost, tuple(indices))
               for cost, indices in exact_module._depth_first_subsets(candidates, None)]
    assert len(visited) == 2 ** len(costs)
    assert set(visited) == reference


def test_equal_cost_search_does_not_rescan_subsets(monkeypatch):
    instance = network([1] * 8)
    checks = 0
    assignments = []

    def count_expiration_checks(deadline):
        nonlocal checks
        checks += 1
        return False

    def unknown(instance, active, **kwargs):
        assignments.append(active)
        return AssignmentResult("unknown", {}, 1)

    monkeypatch.setattr(exact_module, "expired", count_expiration_checks)
    monkeypatch.setattr(exact_module, "assign_exact", unknown)
    result = solve_exact(instance)
    assert result.status == "no_solution"
    assert result.stats["subsets_checked"] == 2 ** 8
    assert len(assignments) == len(set(assignments)) == 2 ** 8 - 1
    # Also counts internal enumeration work, not just yielded subsets.
    assert checks < 15 * 2 ** 8


@pytest.mark.parametrize("costs, expected", [
    ([2, 1, 1], ["s0001"]),
    ([2, 1, 1, 2], ["s0001"]),
    ([2**53 + 1, 2**53, 0.5], ["s0002"]),
])
def test_solution_ties_match_exhaustive_reference(costs, expected):
    instance = network(costs)
    candidates = instance.candidates
    feasible = []
    for size in range(len(candidates) + 1):
        for indices in itertools.combinations(range(len(candidates)), size):
            active = frozenset(candidates[i].id for i in indices)
            if assign_exact(instance, active).status == "feasible":
                cost = sum((Fraction(costs[i]) for i in indices), Fraction())
                feasible.append((cost, size, indices))
    _, _, best = min(feasible)
    result = solve_exact(replace(instance, candidates=list(reversed(candidates))))
    assert result.status == "optimal"
    assert result.solution.active == [candidates[i].id for i in best] == expected


def test_equal_cost_prefers_fewer_candidates_before_ids():
    instance = Instance(
        1, "manual", Area(10, 10), [User("u0", 0, 0, 1), User("u1", 4, 0, 1)],
        [Candidate("a", 0, 0, 1, 1, 1), Candidate("b", 4, 0, 1, 1, 1),
         Candidate("z", 2, 0, 3, 2, 2)], {},
    )
    result = solve_exact(instance)
    assert result.status == "optimal" and result.solution.active == ["z"]


def test_zero_cost_ties_prefer_fewer_candidates_then_ids():
    instance = Instance(
        1, "manual", Area(10, 10), [User("u0", 0, 0, 1), User("u1", 4, 0, 1)],
        [Candidate("zz", 2, 0, 3, 2, 0), Candidate("b", 4, 0, 1, 1, 0),
         Candidate("a", 0, 0, 1, 1, 0), Candidate("z", 2, 0, 3, 2, 0)], {},
    )
    result = solve_exact(instance)
    assert result.status == "optimal" and result.solution.active == ["z"]


def test_random_solutions_match_exhaustive_cost_size_and_id_order():
    rng = random.Random(20261205)
    for _ in range(25):
        users = [User(f"u{i}", rng.randrange(6), 0, rng.randrange(1, 4))
                 for i in range(3)]
        candidates = [Candidate(f"s{i}", rng.randrange(6), 0, rng.randrange(1, 5),
                                rng.randrange(1, 7), rng.randrange(0, 4))
                      for i in range(5)]
        instance = Instance(1, "manual", Area(10, 10), users,
                            list(reversed(candidates)), {})
        reference = []
        for size in range(len(candidates) + 1):
            for indices in itertools.combinations(range(len(candidates)), size):
                active = [candidates[i].id for i in indices]
                assignment = assign_exact(instance, frozenset(active))
                if assignment.status == "feasible":
                    cost = sum(Fraction(candidates[i].cost) for i in indices)
                    reference.append(((cost, size, tuple(active)),
                                      Solution(active, assignment.assignment)))
        result = solve_exact(instance)
        if reference:
            assert result.status == "optimal"
            assert result.solution == min(reference, key=lambda item: item[0])[1]
        else:
            assert result.status == "infeasible" and result.solution is None


def test_random_solutions_match_independent_exhaustive_assignments():
    rng = random.Random(8675309)
    for _ in range(20):
        users = [User(f"u{i}", rng.randrange(5), 0, rng.randrange(1, 4))
                 for i in range(3)]
        candidates = [Candidate(f"s{i}", rng.randrange(5), 0, rng.randrange(1, 4),
                                rng.randrange(1, 6), rng.choice([0, 0.5, 1, 2]))
                      for i in range(5)]
        instance = Instance(1, "manual", Area(10, 10), users,
                            list(reversed(candidates)), {})
        feasible = []
        for size in range(len(candidates) + 1):
            for subset in itertools.combinations(candidates, size):
                active = [candidate.id for candidate in subset]
                for choices in itertools.product(active, repeat=len(users)):
                    solution = Solution(active, dict(zip((u.id for u in users), choices)))
                    if validate_solution(instance, solution).valid:
                        feasible.append((sum((Fraction(c.cost) for c in subset), Fraction()),
                                         size, tuple(active)))
                        break
        result = solve_exact(instance)
        if feasible:
            assert result.status == "optimal"
            assert tuple(result.solution.active) == min(feasible)[2]
        else:
            assert result.status == "infeasible" and result.solution is None


@pytest.mark.parametrize("costs, unknown_id, expected, status", [
    ([2, 1], "s0001", ["s0000"], "feasible"),  # cheaper unknown after incumbent
    ([2, 1], "s0000", ["s0001"], "optimal"),  # unknown more expensive than incumbent
    ([0, 0, 1], "s0000", ["s0001"], "optimal"),  # equal-cost unknown
])
def test_unknown_cost_controls_optimal_status(monkeypatch, costs, unknown_id,
                                              expected, status):
    instance = network(costs)
    real = exact_module.assign_exact

    def limited(instance, active, **kwargs):
        if active == frozenset({unknown_id}):
            return AssignmentResult("unknown", {}, 1)
        return real(instance, active, **kwargs)

    monkeypatch.setattr(exact_module, "assign_exact", limited)
    result = solve_exact(instance, AlgorithmParams(node_limit=10))
    assert result.status == status
    assert result.solution.active == expected


def test_equal_cost_unknown_with_fewer_candidates_preserves_cost_optimality(monkeypatch):
    instance = Instance(
        1, "manual", Area(10, 10), [User("u0", 0, 0, 1), User("u1", 4, 0, 1)],
        [Candidate("a", 0, 0, 1, 1, 1), Candidate("b", 4, 0, 1, 1, 1),
         Candidate("z", 2, 0, 3, 2, 2)], {},
    )
    real = exact_module.assign_exact

    def limited(instance, active, **kwargs):
        if active == frozenset({"z"}):
            return AssignmentResult("unknown", {}, 1)
        return real(instance, active, **kwargs)

    monkeypatch.setattr(exact_module, "assign_exact", limited)
    result = solve_exact(instance)
    assert result.status == "optimal" and result.solution.active == ["a", "b"]


def test_unknown_without_solution_is_not_infeasible(monkeypatch):
    instance = network([1, 2])
    monkeypatch.setattr(exact_module, "assign_exact",
                        lambda *args, **kwargs: AssignmentResult("unknown", {}, 1))
    result = solve_exact(instance)
    assert result.status == "no_solution" and result.solution is None
    assert result.stats["unknown_subsets"] == 3


def test_timeout_during_subset_search(monkeypatch):
    instance = network([1] * 100)
    timed_out = False

    def unknown_at_deadline(instance, active, **kwargs):
        nonlocal timed_out
        timed_out = True
        return AssignmentResult("unknown", {}, 1)

    monkeypatch.setattr(exact_module, "expired", lambda deadline: timed_out)
    monkeypatch.setattr(exact_module, "assign_exact", unknown_at_deadline)
    result = solve_exact(instance, AlgorithmParams(time_limit_s=60))
    assert result.status == "timeout" and result.solution is None
    assert result.stats["subsets_checked"] == 2


def test_timeout_later_in_search_preserves_incumbent(monkeypatch):
    instance = network([2, 1])
    real = exact_module.assign_exact
    timed_out = False

    def limited(instance, active, **kwargs):
        nonlocal timed_out
        if active == frozenset({"s0001"}):
            timed_out = True
            return AssignmentResult("unknown", {}, 1)
        return real(instance, active, **kwargs)

    monkeypatch.setattr(exact_module, "expired", lambda deadline: timed_out)
    monkeypatch.setattr(exact_module, "assign_exact", limited)
    result = solve_exact(instance, AlgorithmParams(time_limit_s=60))
    assert result.status == "timeout" and result.solution.active == ["s0000"]
    assert result.validation.valid


def test_large_subset_enumeration_is_lazy_and_linear_memory():
    candidates = network([1] * 2000).candidates
    tracemalloc.start()
    try:
        first = [(cost, tuple(indices)) for cost, indices in itertools.islice(
            exact_module._depth_first_subsets(candidates, None), 12)]
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert first == [(Fraction(i), tuple(range(i))) for i in range(12)]
    assert peak < 2_000_000
