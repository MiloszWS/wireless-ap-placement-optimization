"""User demand sampling."""

import numpy as np

from wapopt.config import DemandConfig
from wapopt.generators._sampling import uniform_half_open


def generate_demands(n: int, config: DemandConfig,
                     rng: np.random.Generator) -> list[float]:
    """Sample n demands from the configured distribution."""
    if config.mode == "constant":
        return [config.value] * n
    if config.mode == "uniform_int":
        return rng.integers(config.min, config.max, size=n, endpoint=True).tolist()
    if config.mode == "uniform":
        samples = uniform_half_open(rng, config.min, config.max, size=n).tolist()
        if config.min == config.max:
            return [config.min] * n
        if float(config.min) == config.min and float(config.max) == config.max:
            return samples
        low = float(config.min)
        if low < config.min:
            low = float(np.nextafter(low, np.inf))
        if low >= config.max:
            # There is no binary64 value in the interval.
            return [config.min] * n
        for i, sample in enumerate(samples):
            while not config.min <= sample < config.max:
                sample = float(uniform_half_open(rng, config.min, config.max, size=1)[0])
            samples[i] = sample
        return samples
    weights = np.asarray(config.weights, dtype=float)
    return rng.choice(config.values, size=n, p=weights / weights.sum()).tolist()
