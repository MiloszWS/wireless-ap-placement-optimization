import json
from dataclasses import replace
from fractions import Fraction

import numpy as np
import pytest

import wapopt.algorithms.exact as exact_module
import wapopt.algorithms.hybrid as hybrid_module
import wapopt.geometry as geometry
from wapopt.algorithms import solve_exact, solve_greedy, solve_hybrid
from wapopt.assignment import AssignmentResult, assign_exact, assign_greedy
from wapopt.experiments import _gap_percentage
from wapopt.feasibility import feasibility_precheck
from wapopt.instance import Area, Candidate, Instance, User, instance_from_dict, make_instance_id
from wapopt.solution import AlgorithmParams, Solution
from wapopt.validation import validate_solution


def network(users, candidates):
    return Instance(1, "manual", Area(2**54, 100), users, candidates, {})


def test_gap_percentage_handles_large_integer_and_mixed_costs():
    big = int(1e308)
    assert _gap_percentage(4 * big, 2 * big) == 100
    assert _gap_percentage(1e308, big - 1) == float(Fraction(100, big - 1))
    assert _gap_percentage(10**325 + 1, 10**325) == float(Fraction(100, 10**325))
    assert _gap_percentage(big, 5e-324) == float("inf")


def test_exact_orders_and_reports_costs_without_float_rounding():
    n = 2**53
    instance = network([User("u0", 0, 0, 1)],
                       [Candidate("s0", 0, 0, 1, 2, n + 1),
                        Candidate("s1", 0, 0, 1, 2, n)])
    result = solve_exact(instance)
    assert result.status == "optimal"
    assert result.solution.active == ["s1"] and result.cost == n
    report = validate_solution(instance, Solution(["s0"], {"u0": "s0"}))
    assert report.cost == n + 1
    assert json.loads(json.dumps(report.cost)) == n + 1


def test_exact_orders_nonintegral_subset_costs_before_report_rounding():
    n = 2**53
    instance = network([User("u0", 0, 0, 1), User("u1", 10, 0, 1)],
                       [Candidate("s0", 5, 0, 6, 2, n),
                        Candidate("s1", 0, 0, 1, 1, n - 1),
                        Candidate("s2", 10, 0, 1, 1, 0.5)])
    result = solve_exact(instance)
    assert result.status == "optimal" and result.solution.active == ["s1", "s2"]
    # The existing report API cannot represent n - 0.5 as a binary64 number.
    assert result.cost == float(Fraction(n) - Fraction(1, 2))


def test_equal_cost_unknown_does_not_prevent_optimal(monkeypatch):
    instance = network([User("u0", 0, 0, 1)],
                       [Candidate("s0", 0, 0, 1, 2, 1),
                        Candidate("s1", 0, 0, 1, 2, 1)])
    real = exact_module.assign_exact

    def limited(instance, active, **kwargs):
        if active == frozenset({"s0"}):
            return AssignmentResult("unknown", {}, 1)
        return real(instance, active, **kwargs)

    monkeypatch.setattr(exact_module, "assign_exact", limited)
    result = solve_exact(instance)
    assert result.status == "optimal" and result.solution.active == ["s1"]
    assert result.stats["unknown_subsets"] == 1


def test_equal_cost_unknown_with_fewer_candidates_is_still_optimal(monkeypatch):
    instance = network([User("u0", 0, 0, 1), User("u1", 10, 0, 1)],
                       [Candidate("s0", 5, 0, 6, 2, 2),
                        Candidate("s1", 0, 0, 1, 1, 1),
                        Candidate("s2", 10, 0, 1, 1, 1)])
    real = exact_module.assign_exact

    def limited(instance, active, **kwargs):
        if active == frozenset({"s0"}):
            return AssignmentResult("unknown", {}, 1)
        return real(instance, active, **kwargs)

    monkeypatch.setattr(exact_module, "assign_exact", limited)
    result = solve_exact(instance)
    assert result.status == "optimal" and result.solution.active == ["s1", "s2"]
    assert result.stats["unknown_subsets"] == 1


@pytest.mark.parametrize("large", [2**53, 1e16])
def test_exact_capacity_sum_and_reports(large):
    instance = network([User("u0", 0, 0, large), User("u1", 0, 0, 1)],
                       [Candidate("s0", 0, 0, 1, large, 1)])
    solution = Solution(["s0"], {"u0": "s0", "u1": "s0"})
    report = validate_solution(instance, solution)
    assert not report.valid and report.overloaded == {"s0": 1}
    assert report.loads_mbps == {"s0": int(large) + 1}
    assert assign_exact(instance, frozenset({"s0"})).status == "infeasible"
    assert assign_greedy(instance, frozenset({"s0"})).status == "unknown"
    assert feasibility_precheck(instance)["status"] == "infeasible"
    assert solve_exact(instance).status == "infeasible"
    for solve in (solve_greedy, solve_hybrid):
        assert solve(instance).solution is None


def test_capacity_large_single_demand_and_tolerance_boundary():
    n = 2**53
    instance = network([User("u0", 0, 0, n + 1)],
                       [Candidate("s0", 0, 0, 1, n, 1)])
    assert feasibility_precheck(instance)["status"] == "infeasible"
    assert assign_exact(instance, frozenset({"s0"})).status == "infeasible"
    assert not validate_solution(instance, Solution(["s0"], {"u0": "s0"})).valid
    ap = replace(instance.candidates[0], capacity_mbps=1)
    for demand, valid in [(1 + 0.75e-9, True), (1 + 1.25e-9, False)]:
        updated = replace(instance, users=[replace(instance.users[0], demand_mbps=demand)],
                          candidates=[ap])
        report = validate_solution(updated, Solution(["s0"], {"u0": "s0"}))
        assert report.valid is valid
        assert (assign_exact(updated, frozenset({"s0"})).status == "feasible") is valid


def test_capacity_tolerance_is_not_rounded_away_at_large_magnitude():
    n = 2**53
    for extra, valid in [(0.5e-9, True), (2e-9, False)]:
        instance = network([User("u0", 0, 0, n), User("u1", 0, 0, extra)],
                           [Candidate("s0", 0, 0, 1, n, 1)])
        report = validate_solution(instance, Solution(["s0"], {"u0": "s0", "u1": "s0"}))
        assert report.valid is valid
        assert (assign_exact(instance, frozenset({"s0"})).status == "feasible") is valid
        if not valid:
            assert report.overloaded["s0"] == extra


def test_large_integer_geometry_agrees_with_independent_validation():
    n = 2**53
    users = [User("u0", n + 1, 0, 1), User("u1", n, 0, 1)]
    candidates = [Candidate("s0", n, 0, 0.1, 2, 1),
                  Candidate("s1", n + 1, 0, 0.1, 2, 1)]
    instance = network(users, candidates)
    assert geometry.coverage_matrix(instance).tolist() == [[False, True], [True, False]]
    for u in users:
        for c in candidates:
            report = validate_solution(instance, Solution([c.id], {u.id: c.id}))
            assert (u.id not in report.out_of_range) == (u.x_m == c.x_m)
    result = solve_exact(instance)
    assert result.status == "optimal" and result.validation.valid and result.cost == 2


def test_large_radius_comparison_does_not_round_a_unit_outside():
    n = 2**53
    instance = network([User("u0", n + 1, 0, 1)],
                       [Candidate("s0", 0, 0, n, 2, 1)])
    assert not geometry.coverage_matrix(instance)[0, 0]
    assert validate_solution(instance, Solution(["s0"], {"u0": "s0"})).out_of_range == ["u0"]
    assert feasibility_precheck(instance)["status"] == "infeasible"


def test_geometry_fraction_reference_across_chunks():
    rng = np.random.default_rng(42)
    points = [0, 1, 2**53, 2**53 + 1, 2**53 + 2, 1e100, 1e308]
    users = [User(f"u{i}", points[int(rng.integers(len(points)))],
                  points[int(rng.integers(len(points)))], 1) for i in range(130)]
    candidates = [Candidate(f"s{i}", points[int(rng.integers(len(points)))],
                            points[int(rng.integers(len(points)))],
                            points[int(rng.integers(1, len(points)))], 1, 1)
                  for i in range(258)]
    instance = network(users, candidates)
    matrix = geometry.coverage_matrix(instance)
    for i, u in enumerate(users):
        for j, c in enumerate(candidates):
            dx = Fraction(u.x_m) - Fraction(c.x_m)
            dy = Fraction(u.y_m) - Fraction(c.y_m)
            radius = Fraction(c.radius_m) + Fraction(geometry.TOLERANCE)
            assert bool(matrix[i, j]) == (dx * dx + dy * dy <= radius * radius)


def test_coverage_deadline_is_checked_between_bounded_blocks(monkeypatch):
    users = [User(f"u{i}", 0, 0, 1) for i in range(300)]
    candidates = [Candidate(f"s{i}", 10, 0, 1, 300, 1) for i in range(300)]
    instance = network(users, candidates)
    clock = [0.0]
    shapes = []
    real_hypot = np.hypot

    def slow_hypot(x, y):
        shapes.append(x.shape)
        clock[0] = 2.0
        return real_hypot(x, y)

    monkeypatch.setattr(geometry.time, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(geometry.np, "hypot", slow_hypot)
    for solve in (solve_exact, solve_greedy, solve_hybrid):
        clock[0] = 0.0
        shapes.clear()
        result = solve(instance, AlgorithmParams(time_limit_s=1, max_candidates=300))
        assert result.status == "timeout"
        assert shapes == [(128, 256)]
    clock[0] = 0.0
    shapes.clear()
    result = assign_exact(instance, frozenset({"s0"}), deadline=1)
    assert result.status == "unknown" and shapes == [(128, 256)]


def test_hybrid_detects_small_exact_cost_improvement(monkeypatch):
    n = 2**53
    instance = network([User("u0", 0, 0, 1), User("u1", 10, 0, 1)],
                       [Candidate("s0", 0, 0, 1, 1, n),
                        Candidate("s1", 10, 0, 1, 1, 1),
                        Candidate("s2", 5, 0, 6, 2, n)])
    start = Solution(["s0", "s1"], {"u0": "s0", "u1": "s1"})
    monkeypatch.setattr(hybrid_module, "_construct", lambda *args: ("feasible", start))
    result = solve_hybrid(instance)
    assert result.stats["start_cost"] == n + 1
    assert result.solution.active == ["s2"] and result.cost == n


def test_hybrid_removal_orders_by_exact_load_not_rounded_report(monkeypatch):
    n = 2**53
    instance = network([User("u0", 0, 0, n), User("u1", 0, 0, 0.5),
                        User("u2", 0, 0, n)],
                       [Candidate("s0", 0, 0, 1, n + 1, 1),
                        Candidate("s1", 0, 0, 1, n + 1, 1)])
    start = Solution(["s0", "s1"], {"u0": "s0", "u1": "s0", "u2": "s1"})
    attempts = []
    monkeypatch.setattr(hybrid_module, "_construct", lambda *args: ("feasible", start))

    def reject(instance, active, **kwargs):
        attempts.append(active)
        return AssignmentResult("infeasible", {})

    monkeypatch.setattr(hybrid_module, "assign_exact", reject)
    result = solve_hybrid(instance)
    assert result.validation.valid and attempts[0] == frozenset({"s0"})


def test_large_integer_inputs_survive_validated_instance_roundtrip(base_config):
    from wapopt.config import config_from_dict
    from wapopt.generator import generate_instance

    config = base_config
    config["area"] = {"width_m": 2**54, "height_m": 100}
    config["users"]["count"] = {"mode": "fixed", "n": 2}
    config["candidates"]["placement"] = {"mode": "grid", "rows": 1, "cols": 1}
    instance = generate_instance(config_from_dict(config))
    users = [replace(instance.users[0], x_m=2**53 + 1, y_m=0, demand_mbps=2**53),
             replace(instance.users[1], x_m=2**53, y_m=0, demand_mbps=1)]
    candidates = [replace(instance.candidates[0], x_m=2**53, y_m=0,
                          radius_m=2, capacity_mbps=2**53, cost=2**53 + 1)]
    instance = replace(instance, users=users, candidates=candidates,
                       instance_id=make_instance_id("test", 42, instance.area,
                                                    users, candidates))
    restored = instance_from_dict(json.loads(json.dumps(instance.to_dict())))
    assert restored.candidates[0].cost == 2**53 + 1
    assert solve_exact(restored).status == "infeasible"
