"""Euclidean geometry and the shared numerical tolerance."""

import time
from fractions import Fraction

import numpy as np

from wapopt.instance import Instance

TOLERANCE = 1e-9


class _CoverageTimeout(Exception):
    pass


def coverage_matrix(instance: Instance) -> np.ndarray:
    """Return the (users, candidates) boolean reachability matrix."""
    return _coverage_matrix(instance, None)


def _coverage_matrix(instance: Instance, deadline: float | None) -> np.ndarray:
    """Compute bounded blocks, resolving numerically ambiguous pairs exactly."""
    users = np.empty((len(instance.users), 2), dtype=float)
    candidates = np.empty((len(instance.candidates), 2), dtype=float)
    radii = np.empty(len(instance.candidates), dtype=float)
    for i in range(0, len(users), 1024):
        if deadline is not None and time.perf_counter() >= deadline:
            raise _CoverageTimeout
        users[i:i + 1024] = [(u.x_m, u.y_m) for u in instance.users[i:i + 1024]]
    for j in range(0, len(candidates), 1024):
        if deadline is not None and time.perf_counter() >= deadline:
            raise _CoverageTimeout
        block = instance.candidates[j:j + 1024]
        candidates[j:j + 1024] = [(c.x_m, c.y_m) for c in block]
        radii[j:j + 1024] = [c.radius_m for c in block]
    if deadline is not None and time.perf_counter() >= deadline:
        raise _CoverageTimeout
    result = np.empty((len(users), len(candidates)), dtype=bool)
    for i in range(0, len(users), 128):
        for j in range(0, len(candidates), 256):
            if deadline is not None and time.perf_counter() >= deadline:
                raise _CoverageTimeout
            u, c = users[i:i + 128], candidates[j:j + 256]
            r = radii[j:j + 256]
            with np.errstate(over="ignore", invalid="ignore"):
                delta = u[:, None, :] - c[None, :, :]
                distances = np.hypot(delta[:, :, 0], delta[:, :, 1])
                threshold = r[None, :] + TOLERANCE
                # Bound conversion, subtraction, hypot and threshold rounding.
                scale = (np.abs(u[:, None, :]).sum(axis=2)
                         + np.abs(c[None, :, :]).sum(axis=2) + r[None, :]
                         + distances + 1)
                error = 8 * np.finfo(float).eps * scale
                ambiguous = ((np.abs(distances - threshold) <= error)
                             | ~np.isfinite(error) | ~np.isfinite(distances))
            block = distances <= threshold
            for ui, cj in np.argwhere(ambiguous):
                if deadline is not None and time.perf_counter() >= deadline:
                    raise _CoverageTimeout
                user, candidate = instance.users[i + ui], instance.candidates[j + cj]
                dx = Fraction(user.x_m) - Fraction(candidate.x_m)
                dy = Fraction(user.y_m) - Fraction(candidate.y_m)
                radius = Fraction(candidate.radius_m) + Fraction(TOLERANCE)
                block[ui, cj] = dx * dx + dy * dy <= radius * radius
            result[i:i + len(u), j:j + len(c)] = block
    if deadline is not None and time.perf_counter() >= deadline:
        raise _CoverageTimeout
    return result
