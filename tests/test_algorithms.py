import time
import unittest

from algorithms import (
    find_coverage,
    solution_cost,
    solve_exact,
    solve_greedy,
    solve_hybrid,
    validate_assignment,
)


class AlgorithmTests(unittest.TestCase):
    def setUp(self):
        self.users = {
            "first": {"x_m": 0, "y_m": 0, "demand_mbps": 4},
            "second": {"x_m": 0, "y_m": 2, "demand_mbps": 4},
            "third": {"x_m": 6, "y_m": 0, "demand_mbps": 4},
        }
        self.access_points = {
            "local": {"x_m": 0, "y_m": 1, "radius_m": 1, "capacity_mbps": 8, "cost": 1},
            "main": {"x_m": 3, "y_m": 1, "radius_m": 4, "capacity_mbps": 12, "cost": 2},
        }

    def solve(self, method):
        coverage = find_coverage(self.users, self.access_points)
        deadline = time.perf_counter() + 1
        return method(self.users, self.access_points, coverage, deadline)

    def test_exact_finds_optimum_and_hybrid_reduces_cost(self):
        for method, expected_status, expected_cost in (
            (solve_exact, "optimal", 2),
            (solve_greedy, "feasible", 3),
            (solve_hybrid, "feasible", 2),
        ):
            with self.subTest(method=method.__name__):
                status, assignment = self.solve(method)
                self.assertEqual(status, expected_status)
                self.assertTrue(validate_assignment(assignment, self.users, self.access_points))
                self.assertEqual(solution_cost(assignment, self.access_points), expected_cost)

    def test_hybrid_can_replace_two_points_with_one(self):
        self.users["fourth"] = {"x_m": 6, "y_m": 2, "demand_mbps": 4}
        self.access_points["local"]["cost"] = 2
        self.access_points["main"].update(capacity_mbps=16, cost=6)
        self.access_points["right"] = {
            "x_m": 6, "y_m": 1, "radius_m": 1, "capacity_mbps": 8, "cost": 5,
        }
        status, greedy = self.solve(solve_greedy)
        self.assertEqual(status, "feasible")
        self.assertEqual(set(greedy.values()), {"local", "right"})
        status, hybrid = self.solve(solve_hybrid)
        self.assertEqual(status, "feasible")
        self.assertEqual(set(hybrid.values()), {"main"})
        self.assertTrue(validate_assignment(hybrid, self.users, self.access_points))

    def test_heuristic_failure_does_not_report_infeasibility(self):
        self.access_points["main"]["capacity_mbps"] = 3
        self.assertEqual(self.solve(solve_exact), ("infeasible", None))
        self.assertEqual(self.solve(solve_greedy), ("no_solution", None))
        self.assertEqual(self.solve(solve_hybrid), ("no_solution", None))

    def test_validator_rejects_out_of_range_assignment(self):
        assignment = {"first": "local", "second": "local", "third": "local"}
        self.access_points["local"]["capacity_mbps"] = 12
        self.assertFalse(validate_assignment(assignment, self.users, self.access_points))

    def test_validator_rejects_overloaded_access_point(self):
        assignment = {"first": "main", "second": "main", "third": "main"}
        self.access_points["main"]["capacity_mbps"] = 11
        self.assertFalse(validate_assignment(assignment, self.users, self.access_points))


if __name__ == "__main__":
    unittest.main()
