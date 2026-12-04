"""Uniform and rejection-sampled clustered user positions."""

import math

import numpy as np

from wapopt.config import AreaConfig, ConfigError, DistributionConfig
from wapopt.generators._sampling import uniform_half_open


def generate_user_positions(
    n: int, area: AreaConfig, config: DistributionConfig,
    centers_rng: np.random.Generator, positions_rng: np.random.Generator,
) -> tuple[list[tuple[float, float, int | None]], list[list[float]]]:
    """Generate positions and their cluster indices, plus the cluster centers."""
    bounds = np.array([area.width_m, area.height_m])
    if config.mode == "uniform":
        points = uniform_half_open(positions_rng, 0, bounds, size=(n, 2))
        return [(float(p[0]), float(p[1]), None) for p in points], []
    centers = (np.array(config.centers, dtype=float) if config.centers is not None
               else uniform_half_open(centers_rng, 0, bounds, size=(config.cluster_count, 2)))
    clustered = math.floor(n * config.cluster_share + 0.5)
    base, extra = divmod(clustered, config.cluster_count)
    points = []
    for index, center in enumerate(centers):
        for _ in range(base + (index < extra)):
            for _ in range(config.max_attempts_per_point):
                point = positions_rng.normal(center, config.sigma_m)
                if np.all(point >= 0) and np.all(point < bounds):
                    points.append((float(point[0]), float(point[1]), index))
                    break
            else:
                raise ConfigError("users.distribution.max_attempts_per_point: "
                                  "could not sample a point inside the area")
    background = uniform_half_open(positions_rng, 0, bounds, size=(n - clustered, 2))
    points.extend((float(p[0]), float(p[1]), None) for p in background)
    return points, centers.tolist()
