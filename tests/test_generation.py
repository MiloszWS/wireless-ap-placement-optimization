import math
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from wapopt.config import ConfigError, config_from_dict, load_config
from wapopt.generator import generate_instance
from wapopt.generators.candidates import generate_candidates
from wapopt.generators.demand import generate_demands
from wapopt.generators.users import generate_user_positions


@pytest.mark.parametrize(("size", "n", "m"), [
    ("micro", 16, 6), ("small", 32, 12), ("medium", 189, 70), ("large", 756, 280),
])
@pytest.mark.parametrize("distribution", ["uniform", "clustered"])
def test_scenario_counts_and_bounds(size, n, m, distribution):
    path = Path("configs/scenarios") / f"{size}_{distribution}.json"
    instance = generate_instance(load_config(path))
    assert (len(instance.users), len(instance.candidates)) == (n, m)
    for point in [*instance.users, *instance.candidates]:
        assert 0 <= point.x_m < instance.area.width_m
        assert 0 <= point.y_m < instance.area.height_m
    assert all(3 <= user.demand_mbps <= 8 for user in instance.users)


def test_reproducibility_and_independent_streams(base_config):
    base_config["candidates"]["placement"] = {"mode": "random", "count": 10}
    config = config_from_dict(base_config)
    original = generate_instance(config)
    same = generate_instance(config)
    assert original == same
    assert original.instance_id == same.instance_id
    changed_count = generate_instance(config_from_dict(
        base_config, overrides=['users.count={"mode":"fixed","n":5}']))
    assert original.candidates == changed_count.candidates
    clustered = generate_instance(config_from_dict(
        base_config, overrides=['users.distribution.mode="clustered"']))
    assert [u.demand_mbps for u in original.users] == [u.demand_mbps for u in clustered.users]
    assert original.candidates == clustered.candidates


@pytest.mark.parametrize(("demand", "check"), [
    ({"mode": "constant", "value": 2.5}, lambda values: set(values) == {2.5}),
    ({"mode": "uniform_int", "min": 2, "max": 3}, lambda values: set(values) == {2, 3}),
    ({"mode": "uniform_int", "min": 2**63 - 1, "max": 2**63 - 1},
     lambda values: set(values) == {2**63 - 1}),
    ({"mode": "uniform", "min": 2, "max": 3}, lambda values: all(2 <= x < 3 for x in values)),
    ({"mode": "uniform", "min": 3, "max": 3}, lambda values: set(values) == {3}),
    ({"mode": "choice", "values": [2, 7], "weights": [0, 4]}, lambda values: set(values) == {7}),
])
def test_demand_modes(base_config, demand, check):
    base_config["users"]["demand_mbps"] = demand
    instance = generate_instance(config_from_dict(base_config))
    assert check([u.demand_mbps for u in instance.users])


def test_grid_rows_cols(base_config):
    base_config["candidates"]["placement"] = {"mode": "grid", "rows": 2, "cols": 3}
    candidates = generate_instance(config_from_dict(base_config)).candidates
    assert [(c.x_m, c.y_m) for c in candidates] == [
        (10, 11.25), (30, 11.25), (50, 11.25),
        (10, 33.75), (30, 33.75), (50, 33.75)]


def test_random_separation_and_limit(base_config):
    base_config["candidates"]["placement"] = {
        "mode": "random", "count": 10, "margin_m": 3, "min_distance_m": 5}
    candidates = generate_instance(config_from_dict(base_config)).candidates
    for i, candidate in enumerate(candidates):
        assert 3 <= candidate.x_m < 57 and 3 <= candidate.y_m < 42
        for other in candidates[:i]:
            assert math.hypot(candidate.x_m - other.x_m, candidate.y_m - other.y_m) >= 5
    base_config["candidates"]["placement"].update(min_distance_m=100, max_attempts=2)
    with pytest.raises(ConfigError, match="max_attempts"):
        generate_instance(config_from_dict(base_config))


def test_types_largest_remainders_and_tie_break(base_config):
    base_config["candidates"] = {
        "placement": {"mode": "grid", "rows": 1, "cols": 5},
        "types": [
            {"name": "z", "share": 0.5, "radius_m": 2, "capacity_mbps": 10, "cost": 1},
            {"name": "a", "share": 0.5, "radius_m": 3, "capacity_mbps": 20, "cost": 2},
        ],
    }
    first = generate_instance(config_from_dict(base_config))
    assert Counter(c.type for c in first.candidates) == {"a": 3, "z": 2}
    assert first.candidates == generate_instance(config_from_dict(base_config)).candidates


def test_random_types_do_not_depend_on_user_count(base_config):
    base_config["candidates"] = {
        "placement": {"mode": "random", "count": 10},
        "types": [
            {"name": "a", "share": 0.6, "radius_m": 2, "capacity_mbps": 10, "cost": 1},
            {"name": "b", "share": 0.4, "radius_m": 3, "capacity_mbps": 20, "cost": 2},
        ],
    }
    original = generate_instance(config_from_dict(base_config))
    changed = generate_instance(config_from_dict(
        base_config, overrides=['users.count={"mode":"fixed","n":10}']))
    assert original.candidates == changed.candidates
    assert Counter(c.type for c in original.candidates) == {"a": 6, "b": 4}


def test_infeasible_instance_is_returned_with_metadata(base_config):
    base_config["candidates"]["radius_m"] = 0.01
    instance = generate_instance(config_from_dict(base_config))
    assert instance.metadata["feasibility_precheck"]["status"] == "infeasible"
    assert instance.metadata["feasibility_precheck"]["reason"]


def test_cluster_counts_centers_and_statistical_concentration(base_config):
    base_config["users"]["count"] = {"mode": "fixed", "n": 501}
    base_config["users"]["distribution"] = {
        "mode": "clustered", "cluster_count": 3, "cluster_share": 0.8, "sigma_m": 2,
        "centers": [[15, 15], [30, 20], [45, 30]]}
    clustered = generate_instance(config_from_dict(base_config))
    uniform = generate_instance(config_from_dict(
        base_config, overrides=['users.distribution.mode="uniform"']))
    assert Counter(u.cluster for u in clustered.users) == {0: 134, 1: 134, 2: 133, None: 100}
    centers = np.array(clustered.metadata["cluster_centers"])

    def mean_distance(instance):
        points = np.array([(u.x_m, u.y_m) for u in instance.users])
        return np.linalg.norm(points[:, None] - centers, axis=2).min(axis=1).mean()

    assert mean_distance(clustered) < mean_distance(uniform)
    assert all(u.x_m > 0 and u.y_m > 0 for u in clustered.users)


def test_cluster_rejection_attempt_limit(base_config):
    base_config["users"]["distribution"] = {
        "mode": "clustered", "cluster_count": 1, "cluster_share": 1,
        "sigma_m": 1e100, "centers": [[0, 0]], "max_attempts_per_point": 1}
    with pytest.raises(ConfigError, match="max_attempts_per_point"):
        generate_instance(config_from_dict(base_config))


class EndpointFirstRng:
    def __init__(self):
        self.calls = 0

    def uniform(self, low, high, size=None):
        self.calls += 1
        low, high = np.broadcast_arrays(low, high)
        if size is not None:
            low, high = np.broadcast_to(low, size), np.broadcast_to(high, size)
        return np.array(high if self.calls == 1 else low, dtype=float)


def test_uniform_rounding_endpoints_are_resampled(base_config, tmp_path):
    base_config["area"] = {"width_m": 1.0, "height_m": 1.0}
    base_config["users"]["count"] = {"mode": "fixed", "n": 2}
    base_config["users"]["demand_mbps"] = {"mode": "uniform", "min": 1, "max": 2}
    base_config["candidates"]["placement"] = {
        "mode": "random", "count": 2, "margin_m": 0.1,
    }
    config = config_from_dict(base_config)
    positions_rng = EndpointFirstRng()
    positions, _ = generate_user_positions(
        2, config.area, config.users.distribution, EndpointFirstRng(), positions_rng)
    assert all(0 <= x < 1 and 0 <= y < 1 for x, y, _ in positions)
    assert positions_rng.calls == 2
    candidates_rng = EndpointFirstRng()
    candidates = generate_candidates(
        config.area, config.candidates, tmp_path, candidates_rng, np.random.default_rng(1))
    assert all(0.1 <= c.x_m < 0.9 and 0.1 <= c.y_m < 0.9 for c in candidates)
    assert candidates_rng.calls == 3
    demands_rng = EndpointFirstRng()
    demands = generate_demands(2, config.users.demand_mbps, demands_rng)
    assert all(1 <= demand < 2 for demand in demands)
    assert demands_rng.calls == 2


def test_cluster_centers_and_background_resample_rounded_endpoints(base_config):
    base_config["area"] = {"width_m": 1.0, "height_m": 1.0}
    base_config["users"]["count"] = {"mode": "fixed", "n": 2}
    base_config["users"]["distribution"] = {
        "mode": "clustered", "cluster_count": 1, "cluster_share": 0,
    }
    config = config_from_dict(base_config)
    centers_rng, positions_rng = EndpointFirstRng(), EndpointFirstRng()
    positions, centers = generate_user_positions(
        2, config.area, config.users.distribution, centers_rng, positions_rng)
    assert centers == [[0, 0]]
    assert positions == [(0, 0, None), (0, 0, None)]
    assert centers_rng.calls == positions_rng.calls == 2


def test_uniform_demand_adjacent_float_bounds(base_config):
    high = np.nextafter(1.0, np.inf)
    base_config["users"]["demand_mbps"] = {"mode": "uniform", "min": 1.0, "max": high}
    config = config_from_dict(base_config)
    demands = generate_demands(100, config.users.demand_mbps, np.random.default_rng(42))
    assert all(1 <= demand < high for demand in demands)


def test_uniform_demand_bounds_collapsing_to_one_float(base_config):
    low, high = 2**53, 2**53 + 1
    base_config["users"]["demand_mbps"] = {"mode": "uniform", "min": low, "max": high}
    config = config_from_dict(base_config)
    demands = generate_demands(10, config.users.demand_mbps, np.random.default_rng(42))
    assert all(low <= demand < high for demand in demands)


@pytest.mark.parametrize(("low", "high"), [
    (2**53 + 1, 2**53 + 1),
    (2**53 + 1, 2**53 + 2),
    (2**53 + 1, 2**53 + 4),
])
def test_uniform_demand_with_unrepresentable_integer_bounds(base_config, low, high):
    base_config["users"]["demand_mbps"] = {"mode": "uniform", "min": low, "max": high}
    config = config_from_dict(base_config)
    demands = generate_demands(20, config.users.demand_mbps, np.random.default_rng(42))
    assert all(low <= demand and (demand < high if low < high else demand == high)
               for demand in demands)
