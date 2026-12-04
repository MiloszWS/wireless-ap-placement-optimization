"""Grid, random and CSV candidate placement."""

import csv
import math
from pathlib import Path

import numpy as np

from wapopt.config import AreaConfig, CandidatesConfig, ConfigError
from wapopt.generators._sampling import uniform_half_open
from wapopt.instance import Candidate


def _read_csv(path: Path, area: AreaConfig) -> list[dict]:
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file, strict=True)
            required = {"id", "x_m", "y_m"}
            allowed = required | {"radius_m", "capacity_mbps", "cost", "type"}
            headers = reader.fieldnames
            if (not headers or len(headers) != len(set(headers))
                    or not required <= set(headers) or set(headers) - allowed):
                raise ConfigError(f"candidates.placement.path: {path}: invalid CSV headers")
            rows = []
            seen = set()
            for line, row in enumerate(reader, 2):
                prefix = f"candidates.placement.path: {path}:{line}"
                if None in row or any(row[key] is None for key in required):
                    raise ConfigError(f"{prefix}: invalid column count")
                row = {key: value.strip() if value is not None else ""
                       for key, value in row.items()}
                if not row["id"] or row["id"] in seen:
                    raise ConfigError(f"{prefix}: empty or duplicate id")
                seen.add(row["id"])
                for key, limit in (("x_m", area.width_m), ("y_m", area.height_m)):
                    try:
                        value = float(row[key])
                    except ValueError as exc:
                        raise ConfigError(f"{prefix}: invalid {key}") from exc
                    if not math.isfinite(value) or not 0 <= value < limit:
                        raise ConfigError(f"{prefix}: {key} outside area")
                    row[key] = value
                for key in ("radius_m", "capacity_mbps", "cost"):
                    if row.get(key):
                        try:
                            value = float(row[key])
                        except ValueError as exc:
                            raise ConfigError(f"{prefix}: invalid {key}") from exc
                        if not math.isfinite(value) or value <= 0:
                            raise ConfigError(f"{prefix}: {key} must be finite and positive")
                        row[key] = value
                rows.append(row)
            if not rows:
                raise ConfigError(f"candidates.placement.path: {path}: no candidates")
            return rows
    except (OSError, UnicodeError, csv.Error) as exc:
        raise ConfigError(f"candidates.placement.path: {path}: {exc}") from exc


def _type_assignments(rows: list[dict], config: CandidatesConfig,
                      rng: np.random.Generator) -> list:
    count = len(rows)
    if config.types is None:
        return [None] * count
    shares = [t.share for t in config.types]
    total = sum(shares)
    quotas = [count * share / total for share in shares]
    counts = [math.floor(quota) for quota in quotas]
    order = sorted(range(len(counts)),
                   key=lambda i: (-(quotas[i] - counts[i]), config.types[i].name))
    for i in order[:count - sum(counts)]:
        counts[i] += 1
    type_indices = {t.name: i for i, t in enumerate(config.types)}
    for row in rows:
        name = row.get("type")
        if name:
            if name not in type_indices:
                raise ConfigError(f"candidates.placement.path: unknown type {name!r}")
            index = type_indices[name]
            counts[index] -= 1
            if counts[index] < 0:
                raise ConfigError(f"candidates.placement.path: type {name!r} exceeds its quota")
    types = [t for t, n in zip(config.types, counts) for _ in range(n)]
    remaining = iter(types[i] for i in rng.permutation(len(types)))
    return [config.types[type_indices[row["type"]]] if row.get("type") else next(remaining)
            for row in rows]


def generate_candidates(area: AreaConfig, config: CandidatesConfig, source_dir: Path,
                        positions_rng: np.random.Generator,
                        types_rng: np.random.Generator) -> list[Candidate]:
    """Generate candidate positions and parameters; CSV cells override defaults."""
    placement = config.placement
    if placement.mode == "file":
        path = Path(placement.path)
        rows = _read_csv(path if path.is_absolute() else source_dir / path, area)
    elif placement.mode == "grid":
        if placement.spacing_m is not None:
            cols = max(1, math.ceil(area.width_m / placement.spacing_m))
            rows_count = max(1, math.ceil(area.height_m / placement.spacing_m))
        else:
            cols, rows_count = placement.cols, placement.rows
        rows = [{"id": f"s{r * cols + c}", "x_m": (c + 0.5) * (area.width_m / cols),
                 "y_m": (r + 0.5) * (area.height_m / rows_count)}
                for r in range(rows_count) for c in range(cols)]
    else:
        rows = []
        margin = placement.margin_m
        for index in range(placement.count):
            for _ in range(placement.max_attempts):
                x, y = uniform_half_open(
                    positions_rng, [margin, margin],
                    [area.width_m - margin, area.height_m - margin])
                if all(math.hypot(x - row["x_m"], y - row["y_m"])
                       >= placement.min_distance_m for row in rows):
                    rows.append({"id": f"s{index}", "x_m": float(x), "y_m": float(y)})
                    break
            else:
                raise ConfigError("candidates.placement.max_attempts: "
                                  "could not sample a candidate with the required separation")
    assignments = _type_assignments(rows, config, types_rng)
    result = []
    for row, assigned in zip(rows, assignments):
        explicit_type = row.get("type") or None
        defaults = assigned if assigned is not None else config
        result.append(Candidate(
            id=row["id"], x_m=row["x_m"], y_m=row["y_m"],
            radius_m=row.get("radius_m") or defaults.radius_m,
            capacity_mbps=row.get("capacity_mbps") or defaults.capacity_mbps,
            cost=row.get("cost") or defaults.cost,
            type=explicit_type if explicit_type is not None else (
                assigned.name if assigned is not None else None),
        ))
    return result
