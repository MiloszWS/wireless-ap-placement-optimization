import copy

import pytest


@pytest.fixture
def base_config():
    return {
        "schema_version": 1,
        "scenario": "test",
        "seed": 42,
        "area": {"width_m": 60, "height_m": 45},
        "users": {
            "count": {"mode": "density", "density_per_100m2": 1.2},
            "distribution": {"mode": "uniform"},
            "demand_mbps": {"mode": "uniform_int", "min": 3, "max": 8},
        },
        "candidates": {
            "placement": {"mode": "grid", "spacing_m": 15},
            "radius_m": 18,
            "capacity_mbps": 120,
            "cost": 1,
        },
    }


@pytest.fixture
def config_copy(base_config):
    return lambda: copy.deepcopy(base_config)
