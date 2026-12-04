"""Scenario configuration, JSON overrides and validation."""

from __future__ import annotations

import copy
import json
import math
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence


class ConfigError(ValueError):
    """A configuration or generation input is invalid."""


@dataclass(frozen=True)
class AreaConfig:
    width_m: float
    height_m: float


@dataclass(frozen=True)
class CountConfig:
    mode: str
    n: int | None = None
    density_per_100m2: float | None = None


@dataclass(frozen=True)
class DistributionConfig:
    mode: str
    cluster_count: int = 3
    cluster_share: float = 0.8
    sigma_m: float = 8.0
    centers: list[list[float]] | None = None
    max_attempts_per_point: int = 1000


@dataclass(frozen=True)
class DemandConfig:
    mode: str
    value: float | None = None
    min: float | None = None
    max: float | None = None
    values: list[float] | None = None
    weights: list[float] | None = None


@dataclass(frozen=True)
class UsersConfig:
    count: CountConfig
    distribution: DistributionConfig
    demand_mbps: DemandConfig


@dataclass(frozen=True)
class PlacementConfig:
    mode: str
    spacing_m: float | None = None
    rows: int | None = None
    cols: int | None = None
    count: int | None = None
    margin_m: float = 0.0
    min_distance_m: float = 0.0
    max_attempts: int = 1000
    path: str | None = None


@dataclass(frozen=True)
class CandidateTypeConfig:
    name: str
    share: float
    radius_m: float
    capacity_mbps: float
    cost: float


@dataclass(frozen=True)
class CandidatesConfig:
    placement: PlacementConfig
    radius_m: float | None = None
    capacity_mbps: float | None = None
    cost: float | None = None
    types: list[CandidateTypeConfig] | None = None


@dataclass(frozen=True)
class ScenarioConfig:
    schema_version: int
    scenario: str
    seed: int
    area: AreaConfig
    users: UsersConfig
    candidates: CandidatesConfig
    source_dir: Path = field(default_factory=Path.cwd, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        """Return the expanded, JSON-compatible configuration."""
        result = asdict(self)
        result.pop("source_dir")
        # Nulls for mutually exclusive options are not part of the input schema.
        for obj in (result["users"]["count"], result["users"]["demand_mbps"],
                    result["candidates"], result["candidates"]["placement"]):
            for key in list(obj):
                if obj[key] is None:
                    del obj[key]
        placement = result["candidates"]["placement"]
        if placement["mode"] != "random":
            for key in ("margin_m", "min_distance_m", "max_attempts"):
                del placement[key]
        return result


def _object(value: Any, path: str, allowed: set[str], required: set[str]) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{path}: expected an object")
    if any(not isinstance(key, str) for key in value):
        raise ConfigError(f"{path}: object keys must be strings")
    unknown = set(value) - allowed
    if unknown:
        raise ConfigError(f"{path}.{sorted(unknown)[0]}: unknown key")
    missing = required - set(value)
    if missing:
        raise ConfigError(f"{path}.{sorted(missing)[0]}: required key")
    return value


def _number(value: Any, path: str, *, minimum: float = 0, strict: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{path}: expected a number")
    try:
        valid = math.isfinite(value) and (value > minimum if strict else value >= minimum)
    except OverflowError:
        valid = False
    if not valid:
        relation = ">" if strict else ">="
        raise ConfigError(f"{path}: expected a finite number {relation} {minimum}")
    return value


def _integer(value: Any, path: str, minimum: int = 1,
             maximum: int | None = sys.maxsize) -> int:
    if (isinstance(value, bool) or not isinstance(value, int) or value < minimum
            or (maximum is not None and value > maximum)):
        raise ConfigError(f"{path}: expected an integer >= {minimum}"
                          + (f" and <= {maximum}" if maximum is not None else ""))
    return value


def _string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{path}: expected a nonempty string")
    return value


def _mode(obj: dict, path: str, modes: set[str]) -> str:
    mode = obj.get("mode")
    if not isinstance(mode, str) or mode not in modes:
        raise ConfigError(f"{path}.mode: expected one of {sorted(modes)}")
    return mode


def _json_load(text: str, path: str) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict:
        result = {}
        for key, value in items:
            if key in result:
                raise ConfigError(f"{path}: duplicate key {key!r}")
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise ConfigError(f"{path}: invalid JSON constant {value}")

    try:
        return json.loads(text, object_pairs_hook=pairs, parse_constant=invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise ConfigError(f"{path}: invalid JSON: {exc}") from exc


def _validate_override_path(parts: list[str]) -> None:
    objects = {
        "": ScenarioConfig,
        "area": AreaConfig,
        "users": UsersConfig,
        "users.count": CountConfig,
        "users.distribution": DistributionConfig,
        "users.demand_mbps": DemandConfig,
        "candidates": CandidatesConfig,
        "candidates.placement": PlacementConfig,
        "candidates.types.*": CandidateTypeConfig,
    }
    lists = {"users.distribution.centers", "users.distribution.centers.*",
             "users.demand_mbps.values", "users.demand_mbps.weights", "candidates.types"}
    prefix = []
    for index, part in enumerate(parts):
        parent = ".".join(prefix)
        if parent in objects:
            if part not in objects[parent].__dataclass_fields__ or (
                not parent and part == "source_dir"
            ):
                raise ConfigError(f"{'.'.join(parts[:index + 1])}: unknown key")
            prefix.append(part)
        elif parent in lists and part.isdecimal():
            prefix.append("*")
        else:
            raise ConfigError(f"{'.'.join(parts)}: invalid override path")


def _apply_override(data: dict, override: str) -> None:
    path, separator, raw = override.partition("=")
    parts = path.split(".")
    if not separator or any(not part for part in parts):
        raise ConfigError(f"{path}: expected path=value")
    _validate_override_path(parts)
    value = _json_load(raw, path)
    current: Any = data
    for part in parts[:-1]:
        if isinstance(current, dict):
            if part not in current:
                current[part] = {}
            current = current[part]
        elif isinstance(current, list) and part.isdecimal() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise ConfigError(f"{path}: cannot traverse {part}")
    key = parts[-1]
    if isinstance(current, dict):
        current[key] = value
    elif isinstance(current, list) and key.isdecimal() and int(key) < len(current):
        current[int(key)] = value
    else:
        raise ConfigError(f"{path}: invalid override path")


def _reconcile_overrides(original: dict, data: dict, overrides: Sequence[str]) -> None:
    paths = {override.partition("=")[0] for override in overrides}
    modes = {
        "users.count": {"fixed": {"n"}, "density": {"density_per_100m2"}},
        "users.demand_mbps": {"constant": {"value"}, "uniform_int": {"min", "max"},
                              "uniform": {"min", "max"}, "choice": {"values", "weights"}},
        "candidates.placement": {"grid": {"spacing_m", "rows", "cols"},
                                 "random": {"count", "margin_m", "min_distance_m", "max_attempts"},
                                 "file": {"path"}},
    }
    for path, options in modes.items():
        if f"{path}.mode" not in paths:
            continue
        before, after = original, data
        for part in path.split("."):
            before = before.get(part, {}) if isinstance(before, dict) else {}
            after = after.get(part, {}) if isinstance(after, dict) else {}
        if (not isinstance(after, dict) or not isinstance(before, dict)
                or after.get("mode") == before.get("mode")):
            continue
        mode = after.get("mode")
        if not isinstance(mode, str) or mode not in options:
            continue
        for key in set().union(*options.values()) - options[mode]:
            if f"{path}.{key}" not in paths:
                after.pop(key, None)

    candidates = data.get("candidates", {})
    placement = candidates.get("placement", {}) if isinstance(candidates, dict) else {}
    if isinstance(placement, dict) and placement.get("mode") == "grid":
        prefix = "candidates.placement."
        if prefix + "spacing_m" in paths and not ({prefix + "rows", prefix + "cols"} & paths):
            placement.pop("rows", None)
            placement.pop("cols", None)
        if ({prefix + "rows", prefix + "cols"} & paths) and prefix + "spacing_m" not in paths:
            placement.pop("spacing_m", None)
    if isinstance(candidates, dict):
        common = {"radius_m", "capacity_mbps", "cost"}
        common_paths = {"candidates." + key for key in common}
        type_paths = {path for path in paths
                      if path == "candidates.types" or path.startswith("candidates.types.")}
        if "candidates.types" in paths and not paths & common_paths:
            for key in common:
                candidates.pop(key, None)
        elif paths & common_paths and not type_paths:
            candidates.pop("types", None)


def config_from_dict(data: dict, *, source_dir: Path | None = None,
                     overrides: Sequence[str] = ()) -> ScenarioConfig:
    """Validate a mapping and return a fully defaulted configuration."""
    data = copy.deepcopy(data)
    if not isinstance(data, dict):
        raise ConfigError("config: expected an object")
    original = copy.deepcopy(data)
    for override in overrides:
        _apply_override(data, override)
    if overrides:
        _reconcile_overrides(original, data, overrides)
    root = _object(data, "config", {"schema_version", "scenario", "seed", "area",
                                   "users", "candidates"},
                   {"schema_version", "scenario", "seed", "area", "users", "candidates"})
    if type(root["schema_version"]) is not int or root["schema_version"] != 1:
        raise ConfigError("schema_version: expected 1")
    scenario = _string(root["scenario"], "scenario")
    seed = _integer(root["seed"], "seed", 0, maximum=None)
    a = _object(root["area"], "area", {"width_m", "height_m"}, {"width_m", "height_m"})
    area = AreaConfig(_number(a["width_m"], "area.width_m"),
                      _number(a["height_m"], "area.height_m"))
    u = _object(root["users"], "users", {"count", "distribution", "demand_mbps"},
                {"count", "distribution", "demand_mbps"})
    c = _object(u["count"], "users.count", {"mode", "n", "density_per_100m2"}, {"mode"})
    mode = _mode(c, "users.count", {"fixed", "density"})
    key = "n" if mode == "fixed" else "density_per_100m2"
    _object(c, "users.count", {"mode", key}, {"mode", key})
    if mode == "fixed":
        count = CountConfig(mode, n=_integer(c[key], f"users.count.{key}"))
    else:
        density = _number(c[key], f"users.count.{key}")
        try:
            n_float = density * area.width_m * area.height_m / 100
        except OverflowError as exc:
            raise ConfigError("users.count.density_per_100m2: derived count is too large") from exc
        if not math.isfinite(n_float) or n_float + 0.5 < 1 or n_float > sys.maxsize - 1:
            raise ConfigError("users.count.density_per_100m2: derived count outside supported range")
        count = CountConfig(mode, density_per_100m2=density)

    dpath = "users.distribution"
    d = _object(u["distribution"], dpath, {"mode", "cluster_count", "cluster_share",
                "sigma_m", "centers", "max_attempts_per_point"}, {"mode"})
    mode = _mode(d, dpath, {"uniform", "clustered"})
    k = _integer(d.get("cluster_count", 3), f"{dpath}.cluster_count")
    share = _number(d.get("cluster_share", 0.8), f"{dpath}.cluster_share",
                    strict=False)
    if share > 1:
        raise ConfigError(f"{dpath}.cluster_share: expected <= 1")
    sigma = _number(d.get("sigma_m", 8), f"{dpath}.sigma_m")
    attempts = _integer(d.get("max_attempts_per_point", 1000),
                        f"{dpath}.max_attempts_per_point")
    centers = d.get("centers")
    if centers is not None:
        if not isinstance(centers, list) or len(centers) != k:
            raise ConfigError(f"{dpath}.centers: expected {k} coordinate pairs")
        for index, center in enumerate(centers):
            p = f"{dpath}.centers.{index}"
            if not isinstance(center, list) or len(center) != 2:
                raise ConfigError(f"{p}: expected a coordinate pair")
            for coord, limit in zip(center, (area.width_m, area.height_m)):
                _number(coord, p, strict=False)
                if coord >= limit:
                    raise ConfigError(f"{p}: center outside area")
    distribution = DistributionConfig(mode, k, share, sigma, centers, attempts)

    dp = "users.demand_mbps"
    d = _object(u["demand_mbps"], dp, {"mode", "value", "min", "max", "values",
                                       "weights"}, {"mode"})
    mode = _mode(d, dp, {"constant", "uniform_int", "uniform", "choice"})
    keys = {"constant": {"value"}, "uniform_int": {"min", "max"},
            "uniform": {"min", "max"}, "choice": {"values", "weights"}}[mode]
    _object(d, dp, keys | {"mode"}, keys | {"mode"})
    if mode == "constant":
        demand = DemandConfig(mode, value=_number(d["value"], f"{dp}.value"))
    elif mode in {"uniform", "uniform_int"}:
        check = _integer if mode == "uniform_int" else _number
        low, high = check(d["min"], f"{dp}.min"), check(d["max"], f"{dp}.max")
        if low > high:
            raise ConfigError(f"{dp}.min: must be <= max")
        demand = DemandConfig(mode, min=low, max=high)
    else:
        values, weights = d["values"], d["weights"]
        if not isinstance(values, list) or not values:
            raise ConfigError(f"{dp}.values: expected a nonempty list")
        if not isinstance(weights, list) or len(weights) != len(values):
            raise ConfigError(f"{dp}.weights: expected one weight per value")
        for i, value in enumerate(values):
            _number(value, f"{dp}.values.{i}")
        for i, weight in enumerate(weights):
            _number(weight, f"{dp}.weights.{i}", strict=False)
        try:
            valid_sum = math.isfinite(sum(weights)) and sum(weights) > 0
        except OverflowError:
            valid_sum = False
        if not valid_sum:
            raise ConfigError(f"{dp}.weights: sum must be positive and finite")
        demand = DemandConfig(mode, values=values, weights=weights)

    cp = "candidates"
    c = _object(root["candidates"], cp, {"placement", "radius_m", "capacity_mbps",
                "cost", "types"}, {"placement"})
    p = _object(c["placement"], f"{cp}.placement",
                {"mode", "spacing_m", "rows", "cols", "count", "margin_m",
                 "min_distance_m", "max_attempts", "path"}, {"mode"})
    mode = _mode(p, f"{cp}.placement", {"grid", "random", "file"})
    pp = f"{cp}.placement"
    if mode == "grid":
        _object(p, pp, {"mode", "spacing_m", "rows", "cols"}, {"mode"})
        if ("spacing_m" in p) == ("rows" in p or "cols" in p):
            raise ConfigError(f"{pp}: specify spacing_m or both rows and cols")
        if "spacing_m" in p:
            spacing = _number(p["spacing_m"], f"{pp}.spacing_m")
            try:
                cols = max(1, math.ceil(area.width_m / spacing))
                rows = max(1, math.ceil(area.height_m / spacing))
                valid_grid = cols <= sys.maxsize and rows <= sys.maxsize // cols
            except (OverflowError, ZeroDivisionError):
                valid_grid = False
            if not valid_grid:
                raise ConfigError(f"{pp}.spacing_m: derived grid dimensions are too large")
            placement = PlacementConfig(mode, spacing_m=spacing)
        else:
            _object(p, pp, {"mode", "rows", "cols"}, {"mode", "rows", "cols"})
            placement = PlacementConfig(mode, rows=_integer(p["rows"], f"{pp}.rows"),
                                        cols=_integer(p["cols"], f"{pp}.cols"))
            if placement.rows > sys.maxsize // placement.cols:
                raise ConfigError(f"{pp}: derived grid size is too large")
    elif mode == "random":
        _object(p, pp, {"mode", "count", "margin_m", "min_distance_m", "max_attempts"},
                {"mode", "count"})
        margin = _number(p.get("margin_m", 0), f"{pp}.margin_m", strict=False)
        if margin * 2 >= min(area.width_m, area.height_m):
            raise ConfigError(f"{pp}.margin_m: leaves no area for candidates")
        placement = PlacementConfig(mode, count=_integer(p["count"], f"{pp}.count"),
                                    margin_m=margin,
                                    min_distance_m=_number(p.get("min_distance_m", 0),
                                                           f"{pp}.min_distance_m", strict=False),
                                    max_attempts=_integer(p.get("max_attempts", 1000),
                                                          f"{pp}.max_attempts"))
    else:
        _object(p, pp, {"mode", "path"}, {"mode", "path"})
        placement = PlacementConfig(mode, path=_string(p["path"], f"{pp}.path"))
    if "types" in c:
        if not isinstance(c["types"], list) or not c["types"]:
            raise ConfigError("candidates.types: expected a nonempty list")
        types = []
        for i, t in enumerate(c["types"]):
            tp = f"candidates.types.{i}"
            keys = {"name", "share", "radius_m", "capacity_mbps", "cost"}
            _object(t, tp, keys, keys)
            types.append(CandidateTypeConfig(_string(t["name"], f"{tp}.name"),
                         _number(t["share"], f"{tp}.share", strict=False),
                         _number(t["radius_m"], f"{tp}.radius_m"),
                         _number(t["capacity_mbps"], f"{tp}.capacity_mbps"),
                         _number(t["cost"], f"{tp}.cost")))
            if types[-1].share > 1:
                raise ConfigError(f"{tp}.share: expected <= 1")
        if set(c) & {"radius_m", "capacity_mbps", "cost"}:
            raise ConfigError("candidates.types: cannot combine types with common parameters")
        if len({t.name for t in types}) != len(types):
            raise ConfigError("candidates.types: names must be unique")
        if not math.isclose(sum(t.share for t in types), 1, rel_tol=0, abs_tol=1e-9):
            raise ConfigError("candidates.types: shares must sum to 1")
        candidates = CandidatesConfig(placement, types=types)
    else:
        _object(c, cp, {"placement", "radius_m", "capacity_mbps", "cost"},
                {"placement", "radius_m", "capacity_mbps", "cost"})
        candidates = CandidatesConfig(placement, _number(c["radius_m"], f"{cp}.radius_m"),
                                      _number(c["capacity_mbps"], f"{cp}.capacity_mbps"),
                                      _number(c["cost"], f"{cp}.cost"))
    return ScenarioConfig(1, scenario, seed, area, UsersConfig(count, distribution, demand),
                          candidates, Path(source_dir) if source_dir is not None else Path.cwd())


def load_config(path: Path, overrides: Sequence[str] = ()) -> ScenarioConfig:
    """Load a JSON scenario, applying JSON-valued dotted-path overrides."""
    path = Path(path)
    try:
        data = _json_load(path.read_text(encoding="utf-8"), str(path))
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    return config_from_dict(data, source_dir=path.resolve().parent, overrides=overrides)
