"""Public registry of available placement algorithms."""

from collections.abc import Callable

from wapopt.algorithms.exact import solve_exact
from wapopt.algorithms.greedy import solve_greedy
from wapopt.algorithms.hybrid import solve_hybrid
from wapopt.instance import Instance
from wapopt.solution import AlgorithmParams, RunResult

ALGORITHMS: dict[str, Callable[[Instance, AlgorithmParams], RunResult]] = {
    "exact": solve_exact,
    "greedy": solve_greedy,
    "hybrid": solve_hybrid,
}

__all__ = ["ALGORITHMS", "solve_exact", "solve_greedy", "solve_hybrid"]
