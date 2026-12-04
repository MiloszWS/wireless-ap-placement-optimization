"""Sampling helpers for half-open intervals."""

import numpy as np


def uniform_half_open(rng: np.random.Generator, low, high, size=None) -> np.ndarray:
    """Resample values rounded to an exclusive upper bound."""
    samples = np.asarray(rng.uniform(low, high, size=size))
    lows = np.broadcast_to(np.asarray(low, dtype=float), samples.shape)
    highs = np.broadcast_to(np.asarray(high, dtype=float), samples.shape)
    invalid = (lows < highs) & (samples >= highs)
    while np.any(invalid):
        samples[invalid] = rng.uniform(lows[invalid], highs[invalid])
        invalid = (lows < highs) & (samples >= highs)
    return samples
