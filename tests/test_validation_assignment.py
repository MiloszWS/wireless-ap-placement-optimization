import time
from dataclasses import replace

import pytest

from wapopt.assignment import assign_exact, assign_greedy
from wapopt.feasibility import feasibility_precheck
from wapopt.geometry import TOLERANCE
from wapopt.instance import Area, Candidate, Instance, User
from wapopt.solution import Solution
from wapopt.validation import validate_solution


def instance(users, candidates):
    return Instance(1, "manual", Area(100, 100), users, candidates, {})


def test_validator_boundaries_and_loads():
    ap = Candidate("s0", 0, 0, 1, 2, 3)
    users = [User("u0", 1 + TOLERANCE / 2, 0, 1),
             User("u1", 0, 0, 1 + TOLERANCE / 2)]
    network = instance(users, [ap])
    solution = Solution(["s0"], {"u0": "s0", "u1": "s0"})
    report = validate_solution(network, solution)
    assert report.valid and report.cost == 3
    assert report.loads_mbps["s0"] == pytest.approx(2 + TOLERANCE / 2)
    bad = replace(network, users=[replace(users[0], x_m=1 + TOLERANCE * 2),
                                  replace(users[1], demand_mbps=1 + 2 * TOLERANCE)])
    report = validate_solution(bad, solution)
    assert not report.valid
    assert report.out_of_range == ["u0"]
    assert report.overloaded["s0"] == pytest.approx(2 * TOLERANCE)


def test_validator_reports_all_identifier_and_assignment_errors():
    network = instance([User("u0", 0, 0, 1), User("u1", 3, 0, 1),
                        User("u2", 0, 0, 1), User("u3", 0, 0, 1)],
                       [Candidate("s0", 0, 0, 1, 1, 2),
                        Candidate("s1", 0, 0, 1, 3, 5)])
    solution = Solution(["s0", "s0", "missing"],
                        {"u0": "s0", "u1": "s0", "u2": "s1",
                         "ghost": "s0", "other": "unknown"})
    report = validate_solution(network, solution)
    assert not report.valid
    assert report.cost == 2
    assert report.unassigned == ["u3"]
    assert report.duplicate_or_unknown_ids == ["ghost", "missing", "other", "s0", "unknown"]
    assert report.inactive_assignments == ["u2"]
    assert report.out_of_range == ["u1"]
    assert report.overloaded == {"s0": 1}
    assert report.loads_mbps == {"s0": 2}


def test_absent_solution_is_explicitly_invalid():
    network = instance([User("u0", 0, 0, 1)], [])
    report = validate_solution(network, None)
    assert not report.valid and report.unassigned == ["u0"]
    assert not validate_solution(instance([], []), None).valid
    with pytest.raises(ValueError):
        validate_solution(network, Solution(["s"], {"u0": 42}))


def test_counterexample_is_proven_infeasible():
    network = instance([User(f"u{i}", 0, 0, 6) for i in range(3)],
                       [Candidate(f"s{i}", 0, 0, 1, 10, 1) for i in range(2)])
    assert feasibility_precheck(network)["status"] == "unknown"
    result = assign_exact(network, frozenset({"s0", "s1"}))
    assert result.status == "infeasible" and result.nodes > 0


def test_exact_backtracks_when_greedy_assignment_fails():
    users = [User(f"u{i}", x, 0, d) for i, (x, d) in enumerate(
        [(1, 6), (8, 1), (6, 3), (5, 1), (4, 5), (0, 3)])]
    candidates = [Candidate(f"s{i}", x, 0, r, cap, 1)
                  for i, (x, r, cap) in enumerate([(1, 4, 10), (4, 2, 4),
                                                    (7, 8, 5), (8, 9, 4)])]
    network = instance(users, candidates)
    active = frozenset(c.id for c in candidates)
    assert assign_greedy(network, active).status == "unknown"
    exact = assign_exact(network, active)
    assert exact.status == "feasible"
    assert validate_solution(network, Solution(sorted(active), exact.assignment)).valid


def test_capacity_tolerance_is_per_ap():
    users = [User(f"u{i}", 0, 0, 1 + 0.75 * TOLERANCE) for i in range(2)]
    candidates = [Candidate(f"s{i}", 0, 0, 1, 1, 1) for i in range(2)]
    network = instance(users, candidates)
    result = assign_exact(network, frozenset({"s0", "s1"}))
    assert result.status == "feasible"
    assert validate_solution(network, Solution(["s0", "s1"], result.assignment)).valid
    bad = replace(network, users=[replace(u, demand_mbps=1 + 2 * TOLERANCE)
                                  for u in users])
    assert assign_exact(bad, frozenset({"s0", "s1"})).status == "infeasible"


def test_assignment_rejects_load_rounded_down_by_float():
    network = instance([User("u0", 0, 0, 1e16), User("u1", 0, 0, 1)],
                       [Candidate("s0", 0, 0, 1, 1e16, 1)])
    result = assign_exact(network, frozenset({"s0"}))
    assert result.status == "infeasible"
    report = validate_solution(network, Solution(["s0"], {"u0": "s0", "u1": "s0"}))
    assert not report.valid and report.overloaded == {"s0": 1}


def test_validator_handles_overflowing_invalid_load():
    network = instance([User("u0", 0, 0, 9e307), User("u1", 0, 0, 9e307)],
                       [Candidate("s0", 0, 0, 1, 1e308, 1)])
    result = validate_solution(network, Solution(["s0"], {"u0": "s0", "u1": "s0"}))
    assert not result.valid
    assert result.loads_mbps["s0"] == 2 * int(9e307)
    assert result.overloaded["s0"] > 0


def test_assignment_order_and_limits():
    network = instance([User("u0", 0, 0, 2), User("u1", 0, 0, 3)],
                       [Candidate("b", 0, 0, 1, 10, 1),
                        Candidate("a", 0, 0, 1, 10, 1)])
    active = frozenset({"a", "b"})
    result = assign_exact(network, active)
    assert list(result.assignment) == ["u1", "u0"]
    assert result.assignment == {"u1": "a", "u0": "a"}
    assert assign_exact(network, active, node_limit=0).status == "unknown"
    assert assign_exact(network, active, node_limit=1).status == "unknown"
    assert assign_exact(network, active, deadline=time.perf_counter() - 1).status == "unknown"
    assert assign_exact(network, frozenset()).status == "infeasible"
    with pytest.raises(ValueError):
        assign_exact(network, frozenset({"missing"}))
    with pytest.raises(ValueError):
        assign_exact(network, active, node_limit=-1)
    with pytest.raises(ValueError):
        assign_exact(network, active, deadline=float("nan"))
    with pytest.raises(ValueError):
        assign_greedy(network, {"a"})
