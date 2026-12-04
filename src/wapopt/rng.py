"""Stable, independent random streams for instance generation."""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class RandomStreams:
    cluster_centers: np.random.Generator
    user_positions: np.random.Generator
    user_demands: np.random.Generator
    candidate_positions: np.random.Generator
    candidate_types: np.random.Generator


def make_rng_streams(seed: int) -> RandomStreams:
    """Spawn streams in the fixed order defined by the instance format."""
    children = np.random.SeedSequence(seed).spawn(5)
    return RandomStreams(*(np.random.default_rng(child) for child in children))
