"""Top-level synthetic instance generation."""

import math
import platform
from datetime import datetime

import numpy as np

from wapopt.config import ScenarioConfig, config_from_dict
from wapopt.feasibility import feasibility_precheck
from wapopt.generators.candidates import generate_candidates
from wapopt.generators.demand import generate_demands
from wapopt.generators.users import generate_user_positions
from wapopt.instance import Area, Instance, User, make_instance_id
from wapopt.rng import make_rng_streams


def generate_instance(config: ScenarioConfig) -> Instance:
    """Generate one instance using independent streams and record its provenance."""
    config = config_from_dict(config.to_dict(), source_dir=config.source_dir)
    streams = make_rng_streams(config.seed)
    count = config.users.count
    n = (count.n if count.mode == "fixed" else
         math.floor(count.density_per_100m2 * config.area.width_m * config.area.height_m
                    / 100 + 0.5))
    positions, centers = generate_user_positions(
        n, config.area, config.users.distribution, streams.cluster_centers,
        streams.user_positions)
    demands = generate_demands(n, config.users.demand_mbps, streams.user_demands)
    users = [User(f"u{i}", x, y, demand, cluster)
             for i, ((x, y, cluster), demand) in enumerate(zip(positions, demands))]
    candidates = generate_candidates(config.area, config.candidates, config.source_dir,
                                     streams.candidate_positions, streams.candidate_types)
    area = Area(config.area.width_m, config.area.height_m)
    instance_id = make_instance_id(config.scenario, config.seed, area, users, candidates)
    metadata = {
        "scenario": config.scenario, "seed": config.seed, "n": n, "m": len(candidates),
        "cluster_centers": centers, "config": config.to_dict(), "generator_version": "0.1.0",
        "python_version": platform.python_version(), "numpy_version": np.__version__,
        "created_at": datetime.now().astimezone().isoformat(),
    }
    instance = Instance(1, instance_id, area, users, candidates, metadata)
    metadata["feasibility_precheck"] = feasibility_precheck(instance)
    return instance
