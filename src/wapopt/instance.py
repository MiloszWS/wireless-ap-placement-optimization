"""Instance data model, canonical identifiers and JSON persistence."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from wapopt._io import atomic_text_write


class InstanceError(ValueError):
    """An instance file does not conform to the instance schema."""


@dataclass(frozen=True)
class Area:
    width_m: float
    height_m: float
    coordinate_system: str = "local_m"


@dataclass(frozen=True)
class User:
    id: str
    x_m: float
    y_m: float
    demand_mbps: float
    cluster: int | None = None


@dataclass(frozen=True)
class Candidate:
    id: str
    x_m: float
    y_m: float
    radius_m: float
    capacity_mbps: float
    cost: float
    type: str | None = None


@dataclass(frozen=True, eq=False)
class Instance:
    __hash__ = None

    schema_version: int
    instance_id: str
    area: Area
    users: list[User]
    candidates: list[Candidate]
    metadata: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Instance):
            return NotImplemented
        left, right = self.to_dict(), other.to_dict()
        left["metadata"].pop("created_at", None)
        right["metadata"].pop("created_at", None)
        return left == right


def make_instance_id(scenario: str, seed: int, area: Area,
                     users: list[User], candidates: list[Candidate]) -> str:
    """Hash only the area, users and candidates using canonical UTF-8 JSON."""
    content = {"area": asdict(area), "users": [asdict(user) for user in users],
               "candidates": [asdict(candidate) for candidate in candidates]}
    encoded = json.dumps(content, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return f"{scenario}-s{seed}-{hashlib.sha256(encoded).hexdigest()[:8]}"


def save_instance(instance: Instance, path: Path) -> None:
    """Write an instance to UTF-8 JSON."""
    text = json.dumps(instance.to_dict(), indent=2, ensure_ascii=False,
                      allow_nan=False) + "\n"
    atomic_text_write(Path(path), lambda stream: stream.write(text))


def _object(value: Any, path: str, keys: set[str]) -> dict:
    if not isinstance(value, dict):
        raise InstanceError(f"{path}: expected an object")
    if set(value) != keys:
        raise InstanceError(f"{path}: expected keys {sorted(keys)}")
    return value


def _number(value: Any, path: str, *, positive: bool = False) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InstanceError(f"{path}: expected a number")
    try:
        valid = math.isfinite(value) and (value > 0 if positive else value >= 0)
    except OverflowError:
        valid = False
    if not valid:
        raise InstanceError(f"{path}: invalid finite number")


def _id(value: Any, path: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise InstanceError(f"{path}: expected a nonempty string")


def instance_from_dict(data: dict[str, Any]) -> Instance:
    """Validate and construct an instance from decoded JSON."""
    root = _object(data, "instance", {"schema_version", "instance_id", "area", "users",
                                      "candidates", "metadata"})
    if type(root["schema_version"]) is not int or root["schema_version"] != 1:
        raise InstanceError("schema_version: expected 1")
    _id(root["instance_id"], "instance_id")
    a = _object(root["area"], "area", {"width_m", "height_m", "coordinate_system"})
    for key in ("width_m", "height_m"):
        _number(a[key], f"area.{key}", positive=True)
    if a["coordinate_system"] != "local_m":
        raise InstanceError("area.coordinate_system: expected local_m")
    area = Area(**a)
    metadata = root["metadata"]
    required = {"scenario", "seed", "n", "m", "cluster_centers", "config",
                "generator_version", "python_version", "numpy_version", "created_at",
                "feasibility_precheck"}
    _object(metadata, "metadata", required)
    _id(metadata["scenario"], "metadata.scenario")
    for key in ("generator_version", "python_version", "numpy_version", "created_at"):
        _id(metadata[key], f"metadata.{key}")
    try:
        timestamp = datetime.fromisoformat(metadata["created_at"])
    except ValueError as exc:
        raise InstanceError("metadata.created_at: expected an ISO timestamp") from exc
    if timestamp.utcoffset() is None:
        raise InstanceError("metadata.created_at: timestamp must include a timezone")
    if type(metadata["seed"]) is not int or metadata["seed"] < 0:
        raise InstanceError("metadata.seed: expected a nonnegative integer")
    if not isinstance(metadata["config"], dict):
        raise InstanceError("metadata.config: expected an object")
    from wapopt.config import ConfigError, config_from_dict

    try:
        config = config_from_dict(metadata["config"])
    except ConfigError as exc:
        raise InstanceError(f"metadata.config: {exc}") from exc
    if config.to_dict() != metadata["config"]:
        raise InstanceError("metadata.config: expected expanded defaults")
    if config.scenario != metadata["scenario"] or config.seed != metadata["seed"]:
        raise InstanceError("metadata.config: scenario or seed does not match metadata")
    if config.area.width_m != area.width_m or config.area.height_m != area.height_m:
        raise InstanceError("metadata.config.area: dimensions do not match instance")
    precheck = metadata["feasibility_precheck"]
    if not isinstance(precheck, dict) or precheck.get("status") not in ("unknown", "infeasible"):
        raise InstanceError("metadata.feasibility_precheck: invalid status")
    if set(precheck) != ({"status", "reason"} if precheck["status"] == "infeasible"
                         else {"status"}):
        raise InstanceError("metadata.feasibility_precheck: invalid keys")
    if precheck["status"] == "infeasible":
        _id(precheck["reason"], "metadata.feasibility_precheck.reason")
    centers = metadata["cluster_centers"]
    if not isinstance(centers, list):
        raise InstanceError("metadata.cluster_centers: expected a list")
    for i, center in enumerate(centers):
        if not isinstance(center, list) or len(center) != 2:
            raise InstanceError(f"metadata.cluster_centers.{i}: expected a pair")
        for value, limit in zip(center, (area.width_m, area.height_m)):
            _number(value, f"metadata.cluster_centers.{i}")
            if value >= limit:
                raise InstanceError(f"metadata.cluster_centers.{i}: outside area")

    def points(key: str, cls: type, fields: set[str]) -> list:
        entries = root[key]
        if not isinstance(entries, list) or not entries:
            raise InstanceError(f"{key}: expected a nonempty list")
        result, ids = [], set()
        valid_user_ids = {f"u{i}" for i in range(len(entries))} if key == "users" else None
        for index, entry in enumerate(entries):
            path = f"{key}.{index}"
            _object(entry, path, fields)
            _id(entry["id"], f"{path}.id")
            if entry["id"] in ids:
                raise InstanceError(f"{path}.id: duplicate identifier")
            if valid_user_ids is not None and entry["id"] not in valid_user_ids:
                raise InstanceError(f"{path}.id: expected an identifier from u0 to u{len(entries) - 1}")
            ids.add(entry["id"])
            for coord, limit in (("x_m", area.width_m), ("y_m", area.height_m)):
                _number(entry[coord], f"{path}.{coord}")
                if entry[coord] >= limit:
                    raise InstanceError(f"{path}.{coord}: outside area")
            if key == "users":
                _number(entry["demand_mbps"], f"{path}.demand_mbps", positive=True)
                cluster = entry["cluster"]
                if cluster is not None and (type(cluster) is not int or not 0 <= cluster < len(centers)):
                    raise InstanceError(f"{path}.cluster: invalid center index")
            else:
                for field in ("radius_m", "capacity_mbps", "cost"):
                    _number(entry[field], f"{path}.{field}", positive=True)
                if entry["type"] is not None:
                    _id(entry["type"], f"{path}.type")
            result.append(cls(**entry))
        return result

    users = points("users", User, {"id", "x_m", "y_m", "demand_mbps", "cluster"})
    candidates = points("candidates", Candidate, {"id", "x_m", "y_m", "radius_m",
                                                   "capacity_mbps", "cost", "type"})
    if type(metadata["n"]) is not int or metadata["n"] != len(users):
        raise InstanceError("metadata.n: inconsistent user count")
    if type(metadata["m"]) is not int or metadata["m"] != len(candidates):
        raise InstanceError("metadata.m: inconsistent candidate count")
    count = config.users.count
    expected_n = (count.n if count.mode == "fixed" else
                  math.floor(count.density_per_100m2 * area.width_m * area.height_m / 100 + 0.5))
    if len(users) != expected_n:
        raise InstanceError("metadata.config.users.count: inconsistent user count")
    expected = make_instance_id(metadata["scenario"], metadata["seed"], area, users, candidates)
    if root["instance_id"] != expected:
        raise InstanceError("instance_id: content hash does not match")
    return Instance(1, root["instance_id"], area, users, candidates, metadata)


def load_instance(path: Path) -> Instance:
    """Read and validate a UTF-8 instance JSON file."""
    from wapopt.config import ConfigError, _json_load

    try:
        data = _json_load(Path(path).read_text(encoding="utf-8"), str(path))
    except (OSError, UnicodeError, ConfigError) as exc:
        raise InstanceError(f"{path}: {exc}") from exc
    return instance_from_dict(data)
