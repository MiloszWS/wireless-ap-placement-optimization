"""Serializable editing state independent of the UI."""

from dataclasses import asdict
from pathlib import Path
from typing import Any

from wapopt_gui.state.form_model import (
    APType, Area, Candidates, Count, Demand, Distribution, NetworkForm, Placement,
)
from wapopt_gui.state.presets import network_preset


def dump_form(form: NetworkForm) -> dict[str, Any]:
    data = asdict(form)
    data["source_dir"] = str(form.source_dir)
    return data


def restore_form(data: dict[str, Any]) -> NetworkForm:
    candidates = data["candidates"]
    return NetworkForm(
        scenario=data["scenario"], seed=data["seed"], area=Area(**data["area"]),
        count=Count(**data["count"]), distribution=Distribution(**data["distribution"]),
        demand=Demand(**data["demand"]),
        candidates=Candidates(
            placement=Placement(**candidates["placement"]),
            radius_m=candidates["radius_m"], capacity_mbps=candidates["capacity_mbps"],
            cost=candidates["cost"],
            types=None if candidates["types"] is None
            else [APType(**item) for item in candidates["types"]],
        ),
        schema_version=data["schema_version"], source_dir=Path(data["source_dir"]),
    )


def default_form(workspace: Path) -> NetworkForm:
    form = network_preset("medium")
    form.source_dir = workspace
    return form
