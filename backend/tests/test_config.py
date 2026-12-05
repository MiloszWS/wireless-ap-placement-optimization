import json

import pytest

from wapopt.config import ConfigError, config_from_dict, load_config


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        ("area.width_m", -1, "area.width_m"),
        ("area.width_m", True, "area.width_m"),
        ("area.height_m", float("inf"), "area.height_m"),
        ("area.widht_m", 2, "area.widht_m"),
        ("schema_version", 2, "schema_version"),
        ("seed", -1, "seed"),
        ("users.count.density_per_100m2", 0.001, "users.count"),
        ("users.demand_mbps.min", 9, "users.demand_mbps.min"),
        ("users.distribution.cluster_share", 1.01, "cluster_share"),
        ("users.distribution.sigma_m", 0, "sigma_m"),
        ("users.distribution.cluster_count", 0, "cluster_count"),
        ("users.distribution.centers", [[60, 2]], "centers"),
        ("candidates.placement.rows", 2, "placement"),
        ("candidates.types", [], "types"),
    ],
)
def test_invalid_config_keys_and_values(base_config, path, value, message):
    current = base_config
    parts = path.split(".")
    for part in parts[:-1]:
        current = current[part]
    current[parts[-1]] = value
    with pytest.raises(ConfigError, match=message):
        config_from_dict(base_config)


@pytest.mark.parametrize(
    "overrides",
    [
        ["users.distribution.mode=\"clustered\"",
         "users.distribution.cluster_count=2", "users.distribution.centers=[[3,4],[5,6]]"],
        ["users.count={\"mode\":\"fixed\",\"n\":20}",
         "users.demand_mbps={\"mode\":\"choice\",\"values\":[2,5],\"weights\":[1,3]}"],
        ["candidates.placement={\"mode\":\"random\",\"count\":8}"],
    ],
)
def test_overrides_and_expanded_defaults(base_config, overrides):
    config = config_from_dict(base_config, overrides=overrides)
    assert config_from_dict(config.to_dict()) == config
    assert config.to_dict()["users"]["distribution"]["max_attempts_per_point"] == 1000


@pytest.mark.parametrize("override", [
    "seed=NaN", "seed=bad", "users..x=1", "seed", "area.width_m.foo=2",
    "candidates.placement.typo=1", "users.distribution.mode=clustered",
])
def test_invalid_override(base_config, override):
    with pytest.raises(ConfigError):
        config_from_dict(base_config, overrides=[override])


def test_load_json_errors(tmp_path, base_config):
    path = tmp_path / "config.json"
    for text in ('{"seed": 1, "seed": 2}', '{"seed": NaN}', '{', '[]'):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(path)
    path.write_text(json.dumps(base_config), encoding="utf-8")
    assert load_config(path, ["seed=5"]).seed == 5
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.json")


@pytest.mark.parametrize("demand", [
    {"mode": "uniform_int", "min": 1.5, "max": 3},
    {"mode": "uniform", "min": 3, "max": 2},
    {"mode": "constant", "value": 0},
    {"mode": "choice", "values": [1, 2], "weights": [0, 0]},
    {"mode": "choice", "values": [1, 2], "weights": [1]},
    {"mode": "choice", "values": [1], "weights": [-1]},
    {"mode": "uniform_int", "min": 1, "max": 2**63},
])
def test_invalid_demand(base_config, demand):
    base_config["users"]["demand_mbps"] = demand
    with pytest.raises(ConfigError, match="users.demand_mbps"):
        config_from_dict(base_config)


@pytest.mark.parametrize("placement", [
    {"mode": "grid", "rows": 2},
    {"mode": "grid", "rows": 2, "cols": 2, "spacing_m": 2},
    {"mode": "random", "count": 2, "margin_m": 22.5},
    {"mode": "random", "count": 2, "min_distance_m": -1},
    {"mode": "random", "count": 2, "max_attempts": 0},
    {"mode": "file", "path": ""},
])
def test_invalid_placement(base_config, placement):
    base_config["candidates"]["placement"] = placement
    with pytest.raises(ConfigError, match="candidates.placement"):
        config_from_dict(base_config)


def test_types_validation_and_list_overrides(base_config):
    base_config["candidates"] = {
        "placement": {"mode": "grid", "rows": 2, "cols": 2},
        "types": [
            {"name": "a", "share": 0.5, "radius_m": 2, "capacity_mbps": 3, "cost": 1},
            {"name": "b", "share": 0.5, "radius_m": 4, "capacity_mbps": 6, "cost": 2},
        ],
    }
    config = config_from_dict(base_config, overrides=[
        "candidates.types.0.share=0.25", "candidates.types.1.share=0.75"])
    assert config.candidates.types[0].share == 0.25
    with pytest.raises(ConfigError, match="shares"):
        config_from_dict(base_config, overrides=["candidates.types.0.share=0.4"])
    with pytest.raises(ConfigError, match="names"):
        config_from_dict(base_config, overrides=['candidates.types.1.name="a"'])


def test_nested_type_override_is_not_discarded_by_common_override(base_config):
    base_config["candidates"] = {
        "placement": {"mode": "grid", "rows": 1, "cols": 1},
        "types": [
            {"name": "a", "share": 1, "radius_m": 2, "capacity_mbps": 3, "cost": 1},
        ],
    }
    with pytest.raises(ConfigError, match=r"candidates\.types\.0\.typo"):
        config_from_dict(base_config, overrides=[
            "candidates.types.0.typo=123", "candidates.radius_m=5",
            "candidates.capacity_mbps=10", "candidates.cost=1",
        ])
    with pytest.raises(ConfigError, match="cannot combine"):
        config_from_dict(base_config, overrides=[
            "candidates.types.0.cost=2", "candidates.radius_m=5",
            "candidates.capacity_mbps=10", "candidates.cost=1",
        ])
    config = config_from_dict(base_config, overrides=[
        "candidates.radius_m=5", "candidates.capacity_mbps=10", "candidates.cost=1",
    ])
    assert config.candidates.types is None


def test_unknown_override_paths_fail_even_if_overwritten(base_config):
    with pytest.raises(ConfigError, match=r"area\.typo"):
        config_from_dict(base_config, overrides=[
            "area.typo=1", 'area={"width_m":60,"height_m":45}',
        ])
    base_config["candidates"] = {
        "placement": {"mode": "grid", "rows": 1, "cols": 1},
        "types": [
            {"name": "a", "share": 1, "radius_m": 2, "capacity_mbps": 3, "cost": 1},
        ],
    }
    with pytest.raises(ConfigError, match=r"candidates\.types\.0\.typo"):
        config_from_dict(base_config, overrides=[
            "candidates.types.0.typo=1",
            'candidates.types=[{"name":"a","share":1,"radius_m":2,'
            '"capacity_mbps":3,"cost":1}]',
        ])


def test_nested_list_override_paths(base_config):
    base_config["users"]["distribution"] = {
        "mode": "clustered", "cluster_count": 1, "centers": [[1, 2]],
    }
    base_config["users"]["demand_mbps"] = {
        "mode": "choice", "values": [2, 5], "weights": [1, 1],
    }
    config = config_from_dict(base_config, overrides=[
        "users.distribution.centers.0.1=4", "users.demand_mbps.values.1=6",
        "users.demand_mbps.weights.0=2",
    ])
    assert config.users.distribution.centers == [[1, 4]]
    assert config.users.demand_mbps.values == [2, 6]
    assert config.users.demand_mbps.weights == [2, 1]


def test_mode_switch_overrides_remove_old_mode_options(base_config):
    config = config_from_dict(base_config, overrides=[
        'users.count.mode="fixed"', "users.count.n=7",
        'users.demand_mbps.mode="constant"', "users.demand_mbps.value=4",
        'candidates.placement.mode="random"', "candidates.placement.count=5",
    ])
    assert config.users.count.n == 7
    assert config.users.demand_mbps.value == 4
    assert config.candidates.placement.count == 5
    assert config_from_dict(config.to_dict()) == config
    with pytest.raises(ConfigError, match="users.count"):
        config_from_dict(base_config, overrides=[
            'users.count.mode="fixed"', "users.count.n=7",
            "users.count.density_per_100m2=3"])


def test_grid_and_common_to_type_override(base_config):
    config = config_from_dict(base_config, overrides=[
        "candidates.placement.rows=2", "candidates.placement.cols=4",
        'candidates.types=[{"name":"a","share":1,"radius_m":2,'
        '"capacity_mbps":10,"cost":3}]',
    ])
    assert config.candidates.placement.spacing_m is None
    assert config.candidates.placement.cols == 4
    assert config.candidates.types[0].name == "a"


def test_override_non_object_is_reported(base_config):
    with pytest.raises(ConfigError, match="candidates"):
        config_from_dict(base_config, overrides=['candidates="invalid"'])
