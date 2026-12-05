"""Typed form state and conversion to backend configurations."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from wapopt_gui.services import backend_api


@dataclass
class Area:
    width_m: float
    height_m: float


@dataclass
class Count:
    mode: str
    n: int | None = None
    density_per_100m2: float | None = None


@dataclass
class Distribution:
    mode: str
    cluster_count: int = 3
    cluster_share: float = 0.8
    sigma_m: float = 8.0
    centers: list[list[float]] | None = None
    max_attempts_per_point: int = 1000


@dataclass
class Demand:
    mode: str
    value: float | None = None
    min: float | None = None
    max: float | None = None
    values: list[float] | None = None
    weights: list[float] | None = None


@dataclass
class Placement:
    mode: str
    spacing_m: float | None = None
    rows: int | None = None
    cols: int | None = None
    count: int | None = None
    margin_m: float = 0.0
    min_distance_m: float = 0.0
    max_attempts: int = 1000
    path: str | None = None


@dataclass
class APType:
    name: str
    share: float
    radius_m: float
    capacity_mbps: float
    cost: float


@dataclass
class Candidates:
    placement: Placement
    radius_m: float | None = None
    capacity_mbps: float | None = None
    cost: float | None = None
    types: list[APType] | None = None


@dataclass
class NetworkForm:
    scenario: str
    seed: int
    area: Area
    count: Count
    distribution: Distribution
    demand: Demand
    candidates: Candidates
    schema_version: int = 1
    source_dir: Path = field(default_factory=Path.cwd, compare=False, repr=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, source_dir: Path | None = None) -> NetworkForm:
        data = backend_api.scenario_from_dict(data, source_dir=source_dir)
        candidates = data["candidates"]
        types = candidates.get("types")
        return cls(
            scenario=data["scenario"], seed=data["seed"], area=Area(**data["area"]),
            count=Count(**data["users"]["count"]),
            distribution=Distribution(**data["users"]["distribution"]),
            demand=Demand(**data["users"]["demand_mbps"]),
            candidates=Candidates(
                Placement(**candidates["placement"]), candidates.get("radius_m"),
                candidates.get("capacity_mbps"), candidates.get("cost"),
                [APType(**item) for item in types] if types is not None else None,
            ),
            schema_version=data["schema_version"],
            source_dir=Path(source_dir) if source_dir is not None else Path.cwd(),
        )

    @classmethod
    def load(cls, path: Path) -> NetworkForm:
        path = Path(path).resolve()
        return cls.from_dict(backend_api.load_scenario(path), source_dir=path.parent)

    def to_dict(self) -> dict[str, Any]:
        count, demand = asdict(self.count), asdict(self.demand)
        candidates = asdict(self.candidates)
        placement = candidates["placement"]
        for obj in (count, demand, candidates, placement):
            for key in [key for key, value in obj.items() if value is None]:
                del obj[key]
        if placement["mode"] != "random":
            for key in ("margin_m", "min_distance_m", "max_attempts"):
                del placement[key]
        data = {
            "schema_version": self.schema_version, "scenario": self.scenario,
            "seed": self.seed, "area": asdict(self.area),
            "users": {"count": count, "distribution": asdict(self.distribution),
                      "demand_mbps": demand}, "candidates": candidates,
        }
        return backend_api.scenario_from_dict(data, source_dir=self.source_dir)


@dataclass
class Algorithm:
    name: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExperimentForm:
    name: str
    bases: list[NetworkForm | str]
    seed_start: int
    seed_count: int
    algorithms: list[Algorithm]
    sweep: dict[str, list[Any]] = field(default_factory=dict)
    time_limit_s: float | None = None
    multiple_bases: bool = False
    source_dir: Path = field(default_factory=Path.cwd, compare=False, repr=False)

    @classmethod
    def from_dict(
        cls, data: dict[str, Any], *, source_dir: Path | None = None,
    ) -> ExperimentForm:
        directory = Path(source_dir) if source_dir is not None else Path.cwd()
        backend_api.validate_experiment(data, source_dir=directory)
        multiple = "base_scenarios" in data
        bases = data["base_scenarios"] if multiple else [data["base_scenario"]]
        return cls(
            name=data["name"],
            bases=[NetworkForm.from_dict(b, source_dir=directory) if isinstance(b, dict)
                   else b for b in bases],
            seed_start=data["seeds"]["start"], seed_count=data["seeds"]["count"],
            algorithms=[Algorithm(a["name"], dict(a.get("params", {})))
                        for a in data["algorithms"]],
            sweep=data.get("sweep", {}).copy(),
            time_limit_s=data.get("time_limit_s",
                                  data["algorithms"][0].get("params", {}).get("time_limit_s")),
            multiple_bases=multiple, source_dir=directory,
        )

    @classmethod
    def load(cls, path: Path) -> ExperimentForm:
        path = Path(path).resolve()
        return cls.from_dict(backend_api.load_experiment(path), source_dir=path.parent)

    def to_dict(self) -> dict[str, Any]:
        bases = []
        for base in self.bases:
            if isinstance(base, NetworkForm):
                scenario = base.to_dict()
                placement = scenario["candidates"]["placement"]
                if (placement["mode"] == "file"
                        and not Path(placement["path"]).is_absolute()
                        and base.source_dir.resolve() != self.source_dir.resolve()):
                    raise ValueError(
                        "candidates.placement.path: relative CSV path has a different "
                        "base directory; import it or use an absolute path"
                    )
                bases.append(scenario)
            else:
                bases.append(base)
        if not self.multiple_bases and len(bases) != 1:
            raise ValueError("base_scenario: expected exactly one base")
        data = {
            "name": self.name, "seeds": {"start": self.seed_start, "count": self.seed_count},
            "sweep": self.sweep,
            "algorithms": [{"name": a.name, **({"params": dict(a.params)} if a.params else {})}
                           for a in self.algorithms],
            "time_limit_s": self.time_limit_s,
            ("base_scenarios" if self.multiple_bases else "base_scenario"):
                bases if self.multiple_bases else bases[0],
        }
        backend_api.validate_experiment(data, source_dir=self.source_dir)
        return data
