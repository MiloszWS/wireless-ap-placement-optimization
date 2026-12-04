import copy
import hashlib
import json
import math
from dataclasses import replace

import pytest

from wapopt.config import config_from_dict
from wapopt.feasibility import feasibility_precheck
from wapopt.generator import generate_instance
from wapopt.geometry import TOLERANCE, coverage_matrix
from wapopt.instance import (
    Area,
    Candidate,
    Instance,
    InstanceError,
    User,
    instance_from_dict,
    load_instance,
    make_instance_id,
    save_instance,
)


def test_round_trip_hash_and_timestamp_equality(base_config, tmp_path):
    instance = generate_instance(config_from_dict(base_config))
    path = tmp_path / "instance.json"
    save_instance(instance, path)
    loaded = load_instance(path)
    assert loaded == instance
    assert loaded.to_dict() == instance.to_dict()
    data = instance.to_dict()
    content = {key: data[key] for key in ("area", "users", "candidates")}
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False).encode("utf-8")
    assert instance.instance_id == f"test-s42-{hashlib.sha256(canonical).hexdigest()[:8]}"
    changed = copy.deepcopy(instance.metadata)
    changed["created_at"] = "another timestamp"
    assert replace(instance, metadata=changed) == instance
    changed["n"] += 1
    assert replace(instance, metadata=changed) != instance
    assert "T" in instance.metadata["created_at"]
    assert instance.metadata["config"]["users"]["distribution"]["cluster_count"] == 3


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(schema_version=True),
    lambda d: d["area"].update(width_m=-1),
    lambda d: d["area"].update(coordinate_system="geo"),
    lambda d: d["users"][0].update(x_m=60),
    lambda d: d["users"][0].update(demand_mbps=0),
    lambda d: d["users"][0].update(cluster=100),
    lambda d: d["users"][1].update(id=d["users"][0]["id"]),
    lambda d: d["candidates"][0].update(cost=float("nan")),
    lambda d: d["metadata"].update(m=0),
    lambda d: d["metadata"].update(created_at="not-a-timestamp"),
    lambda d: d["metadata"]["config"]["users"].update(extra=1),
    lambda d: d["metadata"]["config"].update(seed=999),
    lambda d: d["metadata"].update(feasibility_precheck={"status": []}),
    lambda d: d.update(instance_id="wrong"),
    lambda d: d.update(unknown=1),
])
def test_reject_invalid_instance(base_config, mutate):
    data = generate_instance(config_from_dict(base_config)).to_dict()
    mutate(data)
    with pytest.raises(InstanceError):
        instance_from_dict(data)


@pytest.mark.parametrize("text", ['{', '{"schema_version":NaN}', '{"x":1,"x":2}', '[]'])
def test_invalid_instance_json(tmp_path, text):
    path = tmp_path / "instance.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(InstanceError):
        load_instance(path)


def test_coverage_tolerance_and_precheck():
    area = Area(100, 100)
    users = [User("u0", 0, 0, 6), User("u1", 0, 0, 6), User("u2", 0, 0, 6)]
    candidates = [Candidate("s0", 1 + TOLERANCE / 2, 0, 1, 10, 1),
                  Candidate("s1", 1 + TOLERANCE * 2, 0, 1, 10, 1)]
    instance = Instance(1, make_instance_id("x", 1, area, users, candidates),
                        area, users, candidates, {})
    assert coverage_matrix(instance).tolist() == [[True, False]] * 3
    assert feasibility_precheck(instance) == {"status": "unknown"}
    too_small = replace(instance, candidates=[replace(candidates[0], capacity_mbps=5)])
    assert "User u0" in feasibility_precheck(too_small)["reason"]
    too_few = replace(instance, candidates=[replace(candidates[0], capacity_mbps=10)])
    assert "Total demand" in feasibility_precheck(too_few)["reason"]


def test_necessary_conditions_do_not_prove_feasibility():
    area = Area(10, 10)
    users = [User(f"u{i}", 0, 0, 6) for i in range(3)]
    candidates = [Candidate(f"s{i}", 0, 0, 1, 10, 1) for i in range(2)]
    instance = Instance(1, "manual", area, users, candidates, {})
    assert feasibility_precheck(instance) == {"status": "unknown"}


def test_capacity_precheck_tolerance():
    instance = Instance(1, "manual", Area(10, 10), [User("u0", 0, 0, 6)],
                        [Candidate("s0", 0, 0, 1, 6 - TOLERANCE / 2, 1)], {})
    assert feasibility_precheck(instance) == {"status": "unknown"}
    instance = replace(instance, candidates=[
        replace(instance.candidates[0], capacity_mbps=6 - 2 * TOLERANCE)])
    assert feasibility_precheck(instance)["status"] == "infeasible"


def test_capacity_precheck_accounts_for_tolerance_per_candidate():
    demand = 1 + 0.75 * TOLERANCE
    instance = Instance(
        1, "manual", Area(10, 10),
        [User(f"u{i}", 0, 0, demand) for i in range(2)],
        [Candidate(f"s{i}", 0, 0, 1, 1, 1) for i in range(2)], {},
    )
    assert all(user.demand_mbps <= candidate.capacity_mbps + TOLERANCE
               for user, candidate in zip(instance.users, instance.candidates))
    assert feasibility_precheck(instance) == {"status": "unknown"}
    overloaded = replace(instance, users=[
        replace(user, demand_mbps=1 + 2 * TOLERANCE) for user in instance.users])
    assert feasibility_precheck(overloaded)["status"] == "infeasible"
    total_overloaded = replace(instance, users=[
        User(f"u{i}", 0, 0, 0.75) for i in range(4)])
    assert "Total demand" in feasibility_precheck(total_overloaded)["reason"]


def test_capacity_precheck_rejects_rounded_down_sum():
    demands = [1e16, 1.0, 1.0]
    instance = Instance(
        1, "manual", Area(10, 10),
        [User(f"u{i}", 0, 0, demand) for i, demand in enumerate(demands)],
        [Candidate("s0", 0, 0, 1, 1e16, 1)], {},
    )
    load = 0.0
    for demand in demands:
        load += demand
    assert load <= instance.candidates[0].capacity_mbps + TOLERANCE
    assert math.fsum(demands) > instance.candidates[0].capacity_mbps
    assert feasibility_precheck(instance)["status"] == "infeasible"


@pytest.mark.parametrize("bad_id", ["alice", "u00", "u999"])
def test_reject_invalid_user_id_even_with_matching_hash(base_config, bad_id):
    instance = generate_instance(config_from_dict(base_config))
    users = [replace(instance.users[0], id=bad_id), *instance.users[1:]]
    data = instance.to_dict()
    data["users"][0]["id"] = bad_id
    data["instance_id"] = make_instance_id(
        instance.metadata["scenario"], instance.metadata["seed"],
        instance.area, users, instance.candidates)
    with pytest.raises(InstanceError, match=r"users\.0\.id"):
        instance_from_dict(data)


def test_user_id_set_does_not_require_list_order(base_config):
    instance = generate_instance(config_from_dict(base_config))
    data = instance.to_dict()
    data["users"].reverse()
    data["instance_id"] = make_instance_id(
        instance.metadata["scenario"], instance.metadata["seed"], instance.area,
        list(reversed(instance.users)), instance.candidates)
    assert instance_from_dict(data).users[0].id == f"u{len(instance.users) - 1}"
