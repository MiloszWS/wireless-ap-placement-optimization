from collections import Counter

import pytest

from wapopt.config import ConfigError, config_from_dict
from wapopt.generator import generate_instance


def test_csv_optional_overrides_and_relative_path(base_config, tmp_path):
    base_config["candidates"]["placement"] = {"mode": "file", "path": "sites.csv"}
    path = tmp_path / "sites.csv"
    path.write_text(
        "id,x_m,y_m,radius_m,capacity_mbps,cost,type\n"
        "alpha,0,1,25,,2,custom\n"
        "beta,59,44\n", encoding="utf-8")
    candidates = generate_instance(config_from_dict(base_config, source_dir=tmp_path)).candidates
    assert [(c.id, c.radius_m, c.capacity_mbps, c.cost, c.type) for c in candidates] == [
        ("alpha", 25, 120, 2, "custom"), ("beta", 18, 120, 1, None)]


def test_csv_explicit_type_and_field_override(base_config, tmp_path):
    base_config["candidates"] = {
        "placement": {"mode": "file", "path": "sites.csv"},
        "types": [
            {"name": "a", "share": 0.5, "radius_m": 2, "capacity_mbps": 10, "cost": 1},
            {"name": "b", "share": 0.5, "radius_m": 3, "capacity_mbps": 20, "cost": 2},
        ],
    }
    path = tmp_path / "sites.csv"
    path.write_text("id,x_m,y_m,type,cost\nx,1,2,b,7\ny,2,3,,\n", encoding="utf-8")
    candidates = generate_instance(config_from_dict(base_config, source_dir=tmp_path)).candidates
    assert (candidates[0].type, candidates[0].radius_m, candidates[0].cost) == ("b", 3, 7)
    assert Counter(c.type for c in candidates) == {"a": 1, "b": 1}
    path.write_text("id,x_m,y_m,type\nx,1,2,missing\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown type"):
        generate_instance(config_from_dict(base_config, source_dir=tmp_path))


def test_csv_explicit_types_cannot_exceed_quotas(base_config, tmp_path):
    base_config["candidates"] = {
        "placement": {"mode": "file", "path": "sites.csv"},
        "types": [
            {"name": "a", "share": 0.5, "radius_m": 2, "capacity_mbps": 10, "cost": 1},
            {"name": "b", "share": 0.5, "radius_m": 3, "capacity_mbps": 20, "cost": 2},
        ],
    }
    path = tmp_path / "sites.csv"
    path.write_text("id,x_m,y_m,type\nx,1,2,b\ny,2,3,b\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="quota"):
        generate_instance(config_from_dict(base_config, source_dir=tmp_path))

    path.write_text("id,x_m,y_m,type\nx,1,2,a\ny,2,3,b\n", encoding="utf-8")
    candidates = generate_instance(config_from_dict(base_config, source_dir=tmp_path)).candidates
    assert [c.type for c in candidates] == ["a", "b"]


def test_csv_mixed_types_fill_remaining_quotas_deterministically(base_config, tmp_path):
    base_config["candidates"] = {
        "placement": {"mode": "file", "path": "sites.csv"},
        "types": [
            {"name": "a", "share": 0.6, "radius_m": 2, "capacity_mbps": 10, "cost": 1},
            {"name": "b", "share": 0.4, "radius_m": 3, "capacity_mbps": 20, "cost": 2},
        ],
    }
    (tmp_path / "sites.csv").write_text(
        "id,x_m,y_m,type,radius_m\n"
        "x,1,1,b,8\ny,2,2,a,\nz,3,3,,\nw,4,4,,\nv,5,5,,\n", encoding="utf-8")
    config = config_from_dict(base_config, source_dir=tmp_path)
    candidates = generate_instance(config).candidates
    assert candidates == generate_instance(config).candidates
    assert Counter(c.type for c in candidates) == {"a": 3, "b": 2}
    assert (candidates[0].type, candidates[0].radius_m) == ("b", 8)
    assert (candidates[1].type, candidates[1].radius_m) == ("a", 2)


@pytest.mark.parametrize("text", [
    "",
    "id,x_m\nx,1\n",
    "id,x_m,y_m,extra\nx,1,2,3\n",
    "id,x_m,y_m,id\nx,1,2,x\n",
    "id,x_m,y_m\nx,1,2\nx,2,3\n",
    "id,x_m,y_m\nx,60,2\n",
    "id,x_m,y_m\nx,NaN,2\n",
    "id,x_m,y_m,radius_m\nx,1,2,-1\n",
    "id,x_m,y_m\nx,1\n",
    "id,x_m,y_m\nx,1,2,3\n",
])
def test_bad_csv(base_config, tmp_path, text):
    base_config["candidates"]["placement"] = {"mode": "file", "path": "sites.csv"}
    (tmp_path / "sites.csv").write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="candidates.placement.path"):
        generate_instance(config_from_dict(base_config, source_dir=tmp_path))
