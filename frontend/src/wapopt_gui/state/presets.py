"""Default network sizes, access points and traffic profiles."""

from dataclasses import replace

from wapopt_gui.state.form_model import APType, NetworkForm

SIZES = {
    "micro": (45, 30, 3),
    "small": (60, 45, 3),
    "medium": (150, 105, 6),
    "large": (300, 210, 12),
}

AP_PRESETS = {
    "standard": APType("standard", 1, 18, 120, 1),
    "efficient": APType("efficient", 1, 25, 300, 2.5),
    "short_range": APType("short_range", 1, 10, 80, 0.6),
}

TRAFFIC_VALUES = (2, 5, 25)
TRAFFIC_WEIGHTS = (0.5, 0.4, 0.1)


def ap_preset(name: str) -> APType:
    return replace(AP_PRESETS[name])


def network_preset(size: str, distribution: str = "uniform") -> NetworkForm:
    width, height, clusters = SIZES[size]
    return NetworkForm.from_dict({
        "schema_version": 1, "scenario": f"{size}_{distribution}", "seed": 42,
        "area": {"width_m": width, "height_m": height},
        "users": {
            "count": {"mode": "density", "density_per_100m2": 1.2},
            "distribution": {"mode": distribution, "cluster_count": clusters},
            "demand_mbps": {"mode": "uniform_int", "min": 3, "max": 8},
        },
        "candidates": {"placement": {"mode": "grid", "spacing_m": 15},
                       "radius_m": 18, "capacity_mbps": 120, "cost": 1},
    })
