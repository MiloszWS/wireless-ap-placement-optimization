"""Network, access point and preview controls."""

from __future__ import annotations

import copy
import json
import logging
import math
import re
import secrets
import sys
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path
from typing import Any
from uuid import uuid4

from nicegui import app, run, ui
from wapopt_gui.upload_limit import MAX_FILE_SIZE

from wapopt_gui import texts
from wapopt_gui.components.visible_plotly import VisiblePlotly
from wapopt_gui.instance_map import instance_figure
from wapopt_gui.services import backend_api
from wapopt_gui.services.job_runner import get_job_runner
from wapopt_gui.services.results_repository import ResultsRepository
from wapopt_gui.state.estimates import estimate_network, quick_diagnosis
from wapopt_gui.state.form_model import (
    APType, Algorithm, Count, Demand, ExperimentForm, NetworkForm, Placement,
)
from wapopt_gui.state.presets import (
    TRAFFIC_VALUES, TRAFFIC_WEIGHTS, ap_preset, network_preset,
)
from wapopt_gui.state.session import default_form, dump_form, restore_form

T = texts.UI
log = logging.getLogger(__name__)


def _number(value: str, integer: bool = False,
            maximum: int | None = sys.maxsize) -> int | float:
    if not isinstance(value, str):
        raise ValueError(T["invalid_number"])
    try:
        normalized = value.strip().replace(",", ".")
        if integer:
            exact = Decimal(normalized)
            if (not exact.is_finite()
                    or (maximum is not None and exact.copy_abs() > maximum)
                    or (maximum is None and not exact.is_zero()
                        and exact.adjusted() >= (sys.get_int_max_str_digits() or 4300))
                    or exact != exact.to_integral_value()):
                raise ValueError(T["invalid_number"])
            return int(exact)
        parsed = float(normalized)
    except (ValueError, InvalidOperation) as exc:
        raise ValueError(T["invalid_number"]) from exc
    if not math.isfinite(parsed):
        raise ValueError(T["invalid_number"])
    return parsed


def _pl(value: int | float | None) -> str:
    if value is None:
        return T["unknown"]
    return f"{value:,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")


def _json_object(content: bytes) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(T["json_duplicate"].format(key=key))
            result[key] = value
        return result

    def invalid(value: str) -> None:
        raise ValueError(T["json_constant"].format(value=value))

    value = json.loads(content.decode("utf-8-sig"), object_pairs_hook=pairs,
                       parse_constant=invalid)
    if not isinstance(value, dict):
        raise ValueError(T["json_object"])
    return value


def _write_workspace(workspace: Path, folder: str, suffix: str, content: bytes,
                     prefix: str = "") -> Path:
    repo = ResultsRepository(workspace)
    directory = repo._inside(workspace / "data" / folder, workspace)
    directory.mkdir(parents=True, exist_ok=True)
    directory = repo._inside(directory, workspace)
    prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", prefix)[:80]
    target = repo._inside(directory / f"{prefix}{uuid4().hex}{suffix}", workspace)
    with target.open("xb") as stream:
        stream.write(content)
    return target


def _write_instance(workspace: Path, folder: str, instance: dict[str, Any],
                    name: str | None = None) -> Path:
    content = backend_api.instance_json(instance).encode("utf-8")
    return _write_workspace(workspace, folder, ".json", content,
                            (name or instance["instance_id"]) + "_")


def workspace_operation(method):
    @wraps(method)
    async def guarded(self, *args, **kwargs):
        wizard = getattr(self, "wizard", self)
        settings = getattr(app.state, "settings", None)
        if settings is not None and settings.workspace != wizard.workspace:
            wizard.error(ValueError(texts.SETTINGS["workspace_changed"]))
            return
        wizard.workspace_operations += 1
        try:
            return await method(self, *args, **kwargs)
        finally:
            wizard.workspace_operations -= 1
    return guarded


class Wizard:
    def __init__(self, workspace: Path):
        self.workspace = workspace.resolve()
        if not hasattr(app.state, "wizard_storage"):
            app.state.wizard_storage = {}
        self.storage = app.state.wizard_storage.setdefault(self.workspace, {})
        stored = self.storage.get("network_form")
        self.form = restore_form(stored) if stored else default_form(self.workspace)
        self.experiment = self.storage.get("experiment")
        self.preset = self.storage.get("preset", "medium")
        self.drafts = dict(self.storage.get("invalid_numbers", {}))
        self.profile_names = list(self.storage.get("profile_names", texts.TRAFFIC_PROFILES))
        self.preview: dict[str, Any] | None = None
        self.preview_config: dict[str, Any] | None = None
        self.result: dict[str, Any] | None = None
        self.figure: Any = None
        self.instance_name = ""
        self.show_ranges = False
        self.algorithm_name = self.storage.get("preview_algorithm", "greedy")
        self.limit_text = self.storage.get("preview_limit", "")
        self.solve_instance_id: str | None = None
        self.file_counts: dict[Path, int] = {}
        self.busy = False
        self.workspace_operations = 0
        self.last_job_status = "idle"
        self.persist()

    def persist(self) -> None:
        self.storage["network_form"] = dump_form(self.form)
        self.storage["profile_names"] = self.profile_names
        self.storage["experiment"] = self.experiment
        self.storage["preset"] = self.preset
        self.storage["preview_algorithm"] = self.algorithm_name
        self.storage["preview_limit"] = self.limit_text
        self.storage["invalid_numbers"] = self.drafts

    def error(self, exc: Exception) -> None:
        ui.notify(T["error"].format(error=str(exc)), type="negative", multi_line=True)

    def unexpected(self) -> None:
        log.exception("Unexpected wizard operation failure")
        ui.notify(T["unexpected"], type="negative")

    def changed(self) -> None:
        self.preset = "custom"
        self.persist()
        if hasattr(self, "experiment_screen"):
            draft = self.experiment_screen.draft
            if not draft.get("distributions_explicit", False):
                draft["distributions"] = [self.form.distribution.mode]
                self.storage["experiment_draft"] = copy.deepcopy(draft)
                if self.experiment_screen.editor_built:
                    self.experiment_screen.editor_view.refresh()
            self.experiment_screen.revision += 1
        self.summary.refresh()
        self.diagnosis.refresh()
        self.count_estimate.refresh()
        if hasattr(self, "preset_label") and not self.preset_label.is_deleted:
            self.preset_label.set_text(T["selected_size"].format(name=T[self.preset]))
        if hasattr(self, "area_label") and not self.area_label.is_deleted:
            self.area_label.set_text(T["area"].format(
                value=_pl(self.form.area.width_m * self.form.area.height_m)))

    def field(self, obj: Any, attr: str, label: str, *, integer: bool = False,
              scale: float = 1, text: bool = False,
              slider: tuple[float, float, float] | None = None) -> None:
        value = getattr(obj, attr)
        key = self.field_key(obj, attr)

        def update(event: Any) -> None:
            try:
                parsed = event.value if text else _number(
                    event.value, integer=integer, maximum=None if label == "seed" else sys.maxsize)
                setattr(obj, attr, parsed if text else parsed / scale if scale != 1 else parsed)
                self.drafts.pop(key, None)
                self.changed()
                if (slider and slider_control.props["min"] <= parsed <= slider_control.props["max"]
                        and slider_control.value != parsed):
                    slider_control.set_value(parsed)
            except (ValueError, TypeError) as exc:
                self.drafts[key] = event.value
                self.changed()
                self.error(exc)

        shown = value if text else (value * scale if value is not None else "")
        input_control = ui.input(T[label], value=self.drafts.get(key, str(shown)),
                                 on_change=update).tooltip(
            texts.HELP.get(label, T[label]))
        if slider:
            def slide(event: Any) -> None:
                input_control.set_value(str(event.value))
            minimum, maximum, step = slider
            slider_control = ui.slider(min=min(minimum, shown), max=max(maximum, shown), step=step,
                                       value=shown, on_change=slide).classes("w-40").tooltip(
                                           texts.HELP.get(label, T[label]))

    def field_key(self, obj: Any, attr: str) -> str:
        form = self.form
        for prefix, candidate in (
            ("form", form), ("area", form.area), ("count", form.count),
            ("distribution", form.distribution), ("demand", form.demand),
            ("candidates", form.candidates), ("placement", form.candidates.placement),
        ):
            if obj is candidate:
                return f"{prefix}.{attr}"
        for index, candidate in enumerate(form.candidates.types or []):
            if obj is candidate:
                return f"types.{index}.{attr}"
        raise ValueError("Unknown form field")

    def clear_drafts(self, prefix: str) -> None:
        self.drafts = {key: value for key, value in self.drafts.items()
                       if not key.startswith(prefix)}

    def shift_drafts(self, prefix: str, removed: int) -> None:
        updated = {}
        for key, value in self.drafts.items():
            parts = key.split(".")
            if len(parts) >= 3 and parts[0] == prefix and parts[1].isdigit():
                index = int(parts[1])
                if index == removed:
                    continue
                if index > removed:
                    parts[1] = str(index - 1)
                    key = ".".join(parts)
            updated[key] = value
        self.drafts = updated

    def require_valid_inputs(self) -> None:
        if self.drafts:
            raise ValueError(T["invalid_number"])

    def choose_size(self, name: str) -> None:
        distribution = self.form.distribution.mode
        self.form = network_preset(name, distribution)
        self.drafts.clear()
        self.form.source_dir = self.workspace
        self.changed()
        self.preset = name
        self.persist()
        self.network.refresh()
        self.access_points.refresh()
        self.preview_view.refresh()

    def set_count_mode(self, mode: str) -> None:
        self.clear_drafts("count.")
        self.form.count = Count(mode, n=16 if mode == "fixed" else None,
                                density_per_100m2=1.2 if mode == "density" else None)
        self.changed()
        self.network.refresh()

    def set_distribution(self, mode: str) -> None:
        self.clear_drafts("distribution.")
        self.clear_drafts("centers.")
        self.form.distribution.mode = mode
        self.changed()
        self.network.refresh()

    def set_demand(self, mode: str) -> None:
        self.clear_drafts("demand.")
        self.clear_drafts("profiles.")
        self.form.demand = {
            "constant": Demand(mode, value=5),
            "uniform_int": Demand(mode, min=3, max=8),
            "uniform": Demand(mode, min=3, max=8),
            "choice": Demand(mode, values=list(TRAFFIC_VALUES), weights=list(TRAFFIC_WEIGHTS)),
        }[mode]
        self.profile_names = list(texts.TRAFFIC_PROFILES)
        self.changed()
        self.network.refresh()

    def set_placement(self, mode: str) -> None:
        self.clear_drafts("placement.")
        self.form.candidates.placement = {
            "spacing": Placement("grid", spacing_m=15),
            "rows": Placement("grid", rows=3, cols=4),
            "random": Placement("random", count=12),
            "file": Placement("file", path=""),
        }[mode]
        self.changed()
        self.access_points.refresh()

    def edit_list(self, values: list, index: int, value: str, key: str,
                  *, scale: float = 1) -> None:
        try:
            values[index] = _number(value) / scale
            self.drafts.pop(key, None)
            self.changed()
        except ValueError as exc:
            self.drafts[key] = value
            self.changed()
            self.error(exc)

    @ui.refreshable
    def network(self) -> None:
        form = self.form
        ui.label(T["presets"]).classes("text-h6")
        with ui.row():
            for name in ("micro", "small", "medium", "large"):
                ui.button(T[name], on_click=lambda name=name: self.choose_size(name))
            ui.button(T["custom"], on_click=self.changed)
            self.preset_label = ui.label(T["selected_size"].format(name=T[self.preset]))
        self.field(form, "scenario", "scenario", text=True)
        with ui.row():
            self.field(form.area, "width_m", "width", slider=(1, 1000, 1))
            self.field(form.area, "height_m", "height", slider=(1, 1000, 1))
        self.area_label = ui.label(T["area"].format(
            value=_pl(form.area.width_m * form.area.height_m)))
        ui.select({"density": T["density"], "fixed": T["fixed"]}, value=form.count.mode,
                  label=T["count"], on_change=lambda e: self.set_count_mode(e.value)).tooltip(
                      texts.HELP["count"])
        if form.count.mode == "fixed":
            self.field(form.count, "n", "n", integer=True)
        else:
            self.field(form.count, "density_per_100m2", "density_value",
                       slider=(0.1, 20, 0.1))
        self.count_estimate()
        ui.select({"uniform": T["uniform"], "clustered": T["clustered"]},
                  value=form.distribution.mode, label=T["distribution"],
                  on_change=lambda e: self.set_distribution(e.value)).tooltip(
                      texts.HELP["distribution"])
        with ui.row():
            for mode, icon in (("uniform", "grain"), ("clustered", "bubble_chart")):
                with ui.card().classes("cursor-pointer items-center").on(
                        "click", lambda _, mode=mode: self.set_distribution(mode)):
                    ui.icon(icon, size="2rem")
                    ui.label(T[mode])
        d = form.distribution
        if d.mode == "clustered":
            with ui.row():
                self.field(d, "cluster_count", "clusters", integer=True)
                self.field(d, "cluster_share", "share", scale=100)
                self.field(d, "sigma_m", "sigma")
                self.field(d, "max_attempts_per_point", "attempts", integer=True)

            def center_mode(event: Any) -> None:
                d.centers = None if event.value == "random" else [[0.0, 0.0]]
                self.clear_drafts("centers.")
                self.changed()
                self.network.refresh()

            ui.select({"random": T["random_centers"], "manual": T["manual_centers"]},
                      value="random" if d.centers is None else "manual", label=T["centers"],
                      on_change=center_mode).tooltip(texts.HELP["centers"])
            if d.centers is not None:
                for i, center in enumerate(d.centers):
                    with ui.row():
                        for j, key in enumerate(("x", "y")):
                            draft_key = f"centers.{i}.{j}"
                            ui.input(T[key], value=self.drafts.get(draft_key, str(center[j])),
                                     on_change=lambda e, center=center, j=j, draft_key=draft_key:
                                     self.edit_list(center, j, e.value, draft_key)).tooltip(
                                         texts.HELP[key])
                        ui.button(T["delete"], on_click=lambda i=i: self.delete_center(i))
                ui.button(T["add_center"], on_click=self.add_center)
        demand = form.demand
        ui.select({"constant": T["constant"], "uniform_int": T["uniform_int"],
                   "uniform": T["continuous"], "choice": T["choice"]},
                  label=T["demand"], value=demand.mode,
                  on_change=lambda e: self.set_demand(e.value)).tooltip(texts.HELP["demand"])
        if demand.mode == "constant":
            self.field(demand, "value", "value")
        elif demand.mode in ("uniform_int", "uniform"):
            with ui.row():
                self.field(demand, "min", "minimum", integer=demand.mode == "uniform_int")
                self.field(demand, "max", "maximum", integer=demand.mode == "uniform_int")
        else:
            for i, (value, weight) in enumerate(zip(demand.values, demand.weights)):
                with ui.row():
                    ui.input(T["profile"], value=self.profile_names[i],
                             on_change=lambda e, i=i: self.profile_name(i, e.value)).tooltip(
                                 texts.HELP["profile"])
                    ui.input(T["value"], value=self.drafts.get(f"profiles.{i}.value", str(value)),
                             on_change=lambda e, i=i: self.edit_list(
                                 demand.values, i, e.value, f"profiles.{i}.value")).tooltip(
                                     texts.HELP["value"])
                    ui.input(T["weight"], value=self.drafts.get(
                        f"profiles.{i}.weight", str(weight * 100)),
                             on_change=lambda e, i=i: self.edit_list(
                                 demand.weights, i, e.value, f"profiles.{i}.weight", scale=100)).tooltip(
                                     texts.HELP["weight"])
                    ui.button(T["delete"], on_click=lambda i=i: self.delete_profile(i))
            ui.button(T["add_profile"], on_click=self.add_profile)

    def add_center(self) -> None:
        self.form.distribution.centers.append([0.0, 0.0])
        self.changed()
        self.network.refresh()

    def delete_center(self, index: int) -> None:
        self.shift_drafts("centers", index)
        self.form.distribution.centers.pop(index)
        self.changed()
        self.network.refresh()

    def profile_name(self, index: int, value: str) -> None:
        self.profile_names[index] = value
        self.persist()

    def add_profile(self) -> None:
        self.form.demand.values.append(1)
        self.form.demand.weights.append(0)
        self.profile_names.append(T["profile"])
        self.changed()
        self.network.refresh()

    def delete_profile(self, index: int) -> None:
        self.shift_drafts("profiles", index)
        self.form.demand.values.pop(index)
        self.form.demand.weights.pop(index)
        self.profile_names.pop(index)
        self.changed()
        self.network.refresh()

    def types(self) -> list[APType]:
        c = self.form.candidates
        if c.types is None:
            c.types = [APType("standard", 1, c.radius_m, c.capacity_mbps, c.cost)]
            c.radius_m = c.capacity_mbps = c.cost = None
            for attr in ("radius_m", "capacity_mbps", "cost"):
                old, new = f"candidates.{attr}", f"types.0.{attr}"
                if old in self.drafts:
                    self.drafts[new] = self.drafts.pop(old)
        return c.types

    def add_type(self, name: str) -> None:
        entries = self.types()
        entry = ap_preset(name)
        used = {item.name for item in entries}
        suffix = 2
        while entry.name in used:
            entry.name = f"{name}_{suffix}"
            suffix += 1
        entries.append(entry)
        self.equalize()
        self.access_points.refresh()

    def delete_type(self, index: int) -> None:
        entries = self.types()
        if len(entries) > 1:
            self.shift_drafts("types", index)
            entries.pop(index)
            self.equalize()
            if len(entries) == 1:
                c = self.form.candidates
                c.radius_m, c.capacity_mbps, c.cost = (
                    entries[0].radius_m, entries[0].capacity_mbps, entries[0].cost)
                c.types = None
                for attr in ("radius_m", "capacity_mbps", "cost"):
                    old, new = f"types.0.{attr}", f"candidates.{attr}"
                    if old in self.drafts:
                        self.drafts[new] = self.drafts.pop(old)
                self.clear_drafts("types.")
                self.changed()
            self.access_points.refresh()

    def equalize(self) -> None:
        entries = self.form.candidates.types
        if entries is None:
            return
        for index in range(len(entries)):
            self.drafts.pop(f"types.{index}.share", None)
        for entry in entries:
            entry.share = 1 / len(entries)
        self.changed()

    @ui.refreshable
    def access_points(self) -> None:
        c = self.form.candidates
        p = c.placement
        mode = ("spacing" if p.spacing_m is not None else "rows") if p.mode == "grid" else p.mode
        ui.select({"spacing": T["spacing"], "rows": T["rows_cols"],
                   "random": T["random"], "file": T["file"]}, value=mode,
                  label=T["placement"], on_change=lambda e: self.set_placement(e.value)).tooltip(
                      texts.HELP["placement"])
        with ui.row():
            if mode == "spacing":
                self.field(p, "spacing_m", "spacing_value")
            elif mode == "rows":
                self.field(p, "rows", "rows", integer=True)
                self.field(p, "cols", "cols", integer=True)
            elif mode == "random":
                for attr, label, integer in (("count", "candidate_count", True),
                                             ("margin_m", "margin", False),
                                             ("min_distance_m", "distance", False),
                                             ("max_attempts", "attempts", True)):
                    self.field(p, attr, label, integer=integer)
            else:
                ui.upload(label=T["upload_csv"], auto_upload=True, max_file_size=MAX_FILE_SIZE,
                          on_upload=self.upload_csv, on_rejected=self.upload_rejected).props(
                              'accept=".csv"').on(
                                  "failed", self.upload_failed,
                                  js_handler="({xhr}) => { if (xhr.status === 413) emit(); }"
                              ).tooltip(texts.HELP["upload_csv"])
                if p.path:
                    ui.label(p.path)
        self.count_estimate()
        ui.label(T["ap_types"]).classes("text-h6")
        entries = c.types or [APType("standard", 1, c.radius_m, c.capacity_mbps, c.cost)]
        for index, entry in enumerate(entries):
            with ui.row():
                if c.types is None:
                    for attr, label in (("radius_m", "radius"), ("capacity_mbps", "capacity"),
                                        ("cost", "cost")):
                        self.field(c, attr, label)
                else:
                    self.field(entry, "name", "name", text=True)
                    self.field(entry, "share", "weight", scale=100)
                    self.field(entry, "radius_m", "radius")
                    self.field(entry, "capacity_mbps", "capacity")
                    self.field(entry, "cost", "cost")
                    ui.button(T["delete"], on_click=lambda index=index: self.delete_type(index))
        with ui.row():
            for name, label in texts.AP_PRESET_NAMES.items():
                ui.button(label, on_click=lambda name=name: self.add_type(name))
            ui.button(T["equalize"], on_click=self.equalize_and_refresh)
        self.diagnosis()

    def equalize_and_refresh(self) -> None:
        self.equalize()
        self.access_points.refresh()

    @ui.refreshable
    def count_estimate(self) -> None:
        try:
            self.require_valid_inputs()
            estimate = estimate_network(self.form, file_counts=self.file_counts)
            area = self.form.area.width_m * self.form.area.height_m
            ui.label(T["count_estimate"].format(n=estimate.n, m=estimate.m,
                                                density=_pl(100 * estimate.n / area)))
        except (ValueError, OSError, ArithmeticError) as exc:
            ui.label(T["error"].format(error=str(exc))).classes("text-negative")

    @ui.refreshable
    def diagnosis(self) -> None:
        ui.label(T["diagnosis"]).classes("text-h6")
        try:
            self.require_valid_inputs()
            d = quick_diagnosis(self.form, file_counts=self.file_counts)
            coverage = T["unknown"] if d.grid_covered is None else T["yes" if d.grid_covered else "no"]
            ui.label(T["diagnosis_values"].format(mean=_pl(d.mean_demand_mbps),
                     demand=_pl(d.total_demand_mbps), capacity=_pl(d.estimated_capacity_mbps),
                     coverage=coverage))
        except (ValueError, OSError, ArithmeticError) as exc:
            ui.label(str(exc)).classes("text-negative")
        ui.label(texts.DIAGNOSIS_NOTE)

    @ui.refreshable
    def summary(self) -> None:
        form = self.form
        try:
            self.require_valid_inputs()
            estimate = estimate_network(form, file_counts=self.file_counts)
            n, m = estimate.n, estimate.m
        except (ValueError, OSError, ArithmeticError) as exc:
            n = m = "?"
            ui.label(T["error"].format(error=str(exc))).classes("text-negative")
        if (hasattr(self, "experiment_screen")
                and (self.storage.get("experiment_edited") or not self.experiment)):
            draft = self.experiment_screen.draft
            combinations = (len(draft["values"]) if draft["parameter"] != "none" else 1)
            combinations *= len(draft["distributions"])
            try:
                instances = combinations * _number(str(draft["seed_count"]), integer=True)
                runs = instances * len(draft["algorithms"])
            except ValueError:
                instances = runs = "?"
        else:
            combinations = math.prod(len(v) for v in self.experiment.get("sweep", {}).values()) \
                if self.experiment else 1
            instances = self.experiment["seeds"]["count"] * combinations if self.experiment else 1
            runs = instances * (len(self.experiment["algorithms"]) if self.experiment else 1)
        ui.label(T["summary"].format(width=_pl(form.area.width_m), height=_pl(form.area.height_m),
                 area=_pl(form.area.width_m * form.area.height_m), n=n, m=m,
                 instances=instances, runs=runs))

    @workspace_operation
    async def upload_csv(self, event: Any) -> None:
        try:
            if event.file.size() > MAX_FILE_SIZE:
                raise ValueError(T["upload_too_large"])
            form = self.form
            placement = form.candidates.placement
            snapshot = dump_form(form)
            content = await event.file.read()
            path = await run.io_bound(_write_workspace, self.workspace, "imports", ".csv", content)
            candidate = copy.deepcopy(form)
            candidate.candidates.placement.path = str(path)
            data = candidate.to_dict()
            count = await run.io_bound(backend_api.candidate_count, data, source_dir=self.workspace)
            if (self.form is not form or form.candidates.placement is not placement
                    or dump_form(form) != snapshot):
                raise ValueError(T["form_changed"])
            placement.path = str(path)
            self.file_counts[path.resolve()] = count
            self.changed()
            self.access_points.refresh()
            ui.notify(T["csv_count"].format(count=count), type="positive")
        except (ValueError, OSError, UnicodeError) as exc:
            self.error(exc)
        except Exception:
            self.unexpected()

    def upload_rejected(self) -> None:
        ui.notify(T["upload_rejected"], type="negative")

    def upload_failed(self) -> None:
        ui.notify(T["upload_too_large"], type="negative")

    @workspace_operation
    async def restore_csv_count(self) -> None:
        p = self.form.candidates.placement
        if p.mode != "file" or not p.path:
            return
        try:
            data = self.safe_scenario()
            path = Path(data["candidates"]["placement"]["path"])
            count = await run.io_bound(backend_api.candidate_count, data, source_dir=self.workspace)
            self.file_counts[path.resolve()] = count
            self.summary.refresh()
            self.diagnosis.refresh()
            self.count_estimate.refresh()
        except (ValueError, OSError) as exc:
            self.error(exc)
        except Exception:
            self.unexpected()

    def safe_scenario(self, form: NetworkForm | None = None) -> dict[str, Any]:
        self.require_valid_inputs()
        form = form or self.form
        data = form.to_dict()
        placement = data["candidates"]["placement"]
        if placement["mode"] == "file":
            path = Path(placement["path"])
            if not path.is_absolute():
                path = form.source_dir / path
            path = ResultsRepository(self.workspace)._inside(path, self.workspace)
            if not path.is_file():
                raise ValueError(T["outside_workspace"])
            placement["path"] = str(path)
        return data

    def experiment_data(self, form: NetworkForm, experiment: dict | None) -> dict[str, Any]:
        if experiment:
            data = experiment
            data["base_scenario"] = self.safe_scenario(form)
        else:
            data = ExperimentForm(
                name="experiment", bases=[NetworkForm.from_dict(self.safe_scenario(form),
                                                               source_dir=self.workspace)],
                seed_start=0, seed_count=1, algorithms=[Algorithm("greedy")],
                source_dir=self.workspace,
            ).to_dict()
        backend_api.validate_experiment(data, source_dir=self.workspace)
        return data

    def imported_experiment(self, data: dict[str, Any]) -> dict[str, Any]:
        data = copy.deepcopy(data)
        if "base_scenarios" in data:
            bases = data.pop("base_scenarios")
            if not isinstance(bases, list) or len(bases) != 1 or "base_scenario" in data:
                raise ValueError(T["multiple_bases_unsupported"])
            data["base_scenario"] = bases[0]
        base = data["base_scenario"]
        if isinstance(base, str):
            path = Path(base)
            if not path.is_absolute():
                raise ValueError(T["relative_base_unsupported"])
            try:
                path = ResultsRepository(self.workspace)._inside(path, self.workspace)
            except ValueError as exc:
                raise ValueError(T["base_outside_workspace"]) from exc
            base = backend_api.load_scenario(path)
            placement = base["candidates"]["placement"]
            if placement["mode"] == "file":
                csv_path = Path(placement["path"])
                if not csv_path.is_absolute():
                    csv_path = path.parent / csv_path
                placement["path"] = str(ResultsRepository(self.workspace)._inside(
                    csv_path, self.workspace))
            data["base_scenario"] = base
        if not isinstance(base, dict):
            raise ValueError(T["unsupported_experiment"])
        backend_api.validate_experiment(data, source_dir=self.workspace)
        return data

    @workspace_operation
    async def save_settings(self) -> None:
        try:
            if (hasattr(self, "experiment_screen")
                    and (self.storage.get("experiment_edited") or not self.experiment)):
                scenario = self.safe_scenario()
                draft = copy.deepcopy(self.experiment_screen.draft)
                from wapopt_gui.experiment_screen import editor_from_draft
                data = await run.io_bound(
                    lambda: editor_from_draft(draft).to_dict(scenario, source_dir=self.workspace))
            else:
                data = await run.io_bound(self.experiment_data, copy.deepcopy(self.form),
                                          copy.deepcopy(self.experiment))
            content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
            path = await run.io_bound(_write_workspace, self.workspace, "settings", ".json", content)
            ui.notify(T["saved"].format(path=path), type="positive")
        except (ValueError, OSError) as exc:
            self.error(exc)
        except Exception:
            self.unexpected()

    @workspace_operation
    async def load_settings(self, event: Any) -> None:
        try:
            original_form = dump_form(self.form)
            original_drafts = dict(self.drafts)
            original_draft = (copy.deepcopy(self.experiment_screen.draft)
                              if hasattr(self, "experiment_screen") else None)
            if event.file.size() > MAX_FILE_SIZE:
                raise ValueError(T["upload_too_large"])
            data = _json_object(await event.file.read())
            experiment = None
            if "base_scenario" in data or "base_scenarios" in data:
                data = await run.io_bound(self.imported_experiment, data)
                from wapopt_gui.experiment_screen import draft_from_config, editor_from_draft
                draft = draft_from_config(data)
                try:
                    await run.io_bound(lambda: editor_from_draft(draft).to_dict(
                        data["base_scenario"], source_dir=self.workspace))
                except ValueError as exc:
                    raise ValueError(f'{T["unsupported_editor"]} {exc}') from exc
                experiment = data
                data = data["base_scenario"]
            else:
                from wapopt_gui.experiment_screen import default_draft
                defaults = getattr(self, "frontend_settings", None)
                draft = (default_draft(defaults.repetitions, defaults.time_limit_s)
                         if defaults else default_draft())
            form = NetworkForm.from_dict(data, source_dir=self.workspace)
            if (dump_form(self.form) != original_form or self.drafts != original_drafts
                    or (hasattr(self, "experiment_screen")
                        and self.experiment_screen.draft != original_draft)):
                raise ValueError(T["form_changed"])
            previous = self.form
            previous_drafts = self.drafts
            self.form = form
            self.drafts = {}
            try:
                self.safe_scenario()
            except (ValueError, OSError):
                self.form = previous
                self.drafts = previous_drafts
                raise
            self.experiment = experiment
            if hasattr(self, "experiment_screen"):
                self.experiment_screen.draft = draft
                self.storage["experiment_draft"] = copy.deepcopy(draft)
                self.storage["experiment_edited"] = False
                if self.experiment_screen.editor_built:
                    self.experiment_screen.editor_view.refresh()
            self.profile_names = [*texts.TRAFFIC_PROFILES]
            if form.demand.values:
                self.profile_names = [f'{T["profile"]} {i + 1}'
                                      for i in range(len(form.demand.values))]
            self.changed()
            self.network.refresh()
            self.access_points.refresh()
            self.preview_view.refresh()
            await self.restore_csv_count()
        except (ValueError, OSError, UnicodeError, RecursionError) as exc:
            self.error(exc)
        except Exception:
            self.unexpected()

    def reset(self) -> None:
        self.form = default_form(self.workspace)
        self.drafts.clear()
        self.experiment = None
        if hasattr(self, "experiment_screen"):
            from wapopt_gui.experiment_screen import default_draft
            defaults = getattr(self, "frontend_settings", None)
            self.experiment_screen.draft = (
                default_draft(defaults.repetitions, defaults.time_limit_s)
                if defaults else default_draft())
            self.storage["experiment_draft"] = copy.deepcopy(self.experiment_screen.draft)
            self.storage["experiment_edited"] = False
            if self.experiment_screen.editor_built:
                self.experiment_screen.editor_view.refresh()
        self.profile_names = list(texts.TRAFFIC_PROFILES)
        self.algorithm_name = "greedy"
        self.limit_text = ""
        self.changed()
        self.preset = "medium"
        self.persist()
        self.network.refresh()
        self.access_points.refresh()
        self.preview_view.refresh()

    @workspace_operation
    async def generate(self) -> None:
        if self.busy:
            return
        self.busy = True
        self.preview_view.refresh()
        try:
            data = self.safe_scenario()
            instance = await run.io_bound(backend_api.generate, data, source_dir=self.workspace)
            check = await run.io_bound(backend_api.precheck, instance)
            figure = await run.io_bound(instance_figure, instance, show_ranges=self.show_ranges)
            self.preview, self.preview_config, self.check = instance, data, check
            self.instance_name = instance["instance_id"]
            self.result = None
            self.figure = figure
        except (ValueError, OSError, RuntimeError) as exc:
            self.error(exc)
        except Exception:
            self.unexpected()
        finally:
            self.busy = False
            self.preview_view.refresh()

    @workspace_operation
    async def solve(self) -> None:
        if self.busy:
            return
        self.busy = True
        try:
            if self.preview is None:
                raise ValueError(T["need_preview"])
            if self.safe_scenario() != self.preview_config:
                raise ValueError(T["stale_preview"])
            limit = _number(self.limit_text) if self.limit_text.strip() else None
            instance, algorithm = self.preview, self.algorithm_name
            path = await run.io_bound(_write_instance, self.workspace, "gui_jobs", instance)
            if self.preview is not instance or self.safe_scenario() != self.preview_config:
                raise ValueError(T["stale_preview"])
            await get_job_runner(self.workspace).start_solve(path, algorithm,
                                                             time_limit_s=limit)
            self.result = None
            self.solve_instance_id = instance["instance_id"]
            self.last_job_status = "running"
            self.preview_view.refresh()
        except (ValueError, OSError, RuntimeError) as exc:
            self.error(exc)
        except Exception:
            self.unexpected()
        finally:
            self.busy = False

    async def stop(self) -> None:
        try:
            await get_job_runner(self.workspace).stop("solve")
        except (ValueError, OSError, RuntimeError) as exc:
            self.error(exc)
        except Exception:
            self.unexpected()

    async def poll(self) -> None:
        state = get_job_runner(self.workspace).snapshot("solve")
        if state.status != self.last_job_status:
            self.last_job_status = state.status
            if (state.status == "finished" and state.result and self.preview
                    and state.result.get("instance_id") == self.solve_instance_id
                    and self.preview["instance_id"] == self.solve_instance_id):
                self.result = state.result
                instance, result, ranges = self.preview, self.result, self.show_ranges
                try:
                    figure = await run.io_bound(instance_figure, instance, result,
                                                show_ranges=ranges)
                    if (self.preview is instance and self.result is result
                            and self.show_ranges == ranges):
                        self.figure = figure
                except (ValueError, KeyError, TypeError) as exc:
                    self.error(exc)
                except Exception:
                    self.unexpected()
            elif state.status == "failed":
                self.error(ValueError(state.error or state.status))
            self.preview_view.refresh()

    @workspace_operation
    async def save_instance(self) -> None:
        try:
            if self.preview is None:
                raise ValueError(T["need_preview"])
            if not self.instance_name.strip():
                raise ValueError(T["instance_name_required"])
            path = await run.io_bound(_write_instance, self.workspace, "generated",
                                      self.preview, self.instance_name)
            ui.notify(T["saved"].format(path=path), type="positive")
        except (ValueError, OSError) as exc:
            self.error(exc)
        except Exception:
            self.unexpected()

    @ui.refreshable
    def preview_view(self) -> None:
        with ui.row():
            self.field(self.form, "seed", "seed", integer=True)
            ui.button(T["random_seed"], on_click=self.random_seed)
            ui.button(T["generate"], on_click=self.generate)
        if self.busy:
            ui.spinner()
            ui.label(T["loading"])
        if self.preview is not None:
            try:
                if self.safe_scenario() != self.preview_config:
                    ui.label(T["stale_preview"]).classes("text-warning")
            except (ValueError, OSError) as exc:
                ui.label(T["error"].format(error=str(exc))).classes("text-negative")
            check = self.check
            with ui.card():
                if check["status"] == "unknown":
                    ui.label(T["check_unknown"]).classes("text-positive")
                else:
                    reason = check["reason"]
                    if reason == "Total demand exceeds total capacity":
                        reason = T["check_capacity"]
                    elif reason.startswith("User ") and " has no reachable candidate " in reason:
                        reason = T["check_user"].format(user=reason.split()[1])
                    ui.label(T["check_infeasible"].format(reason=reason)).classes(
                        "text-negative")
            with ui.row():
                def set_algorithm(event: Any) -> None:
                    self.algorithm_name = event.value
                    self.persist()

                def set_limit(event: Any) -> None:
                    self.limit_text = event.value
                    self.persist()

                ui.select(list(backend_api.algorithm_names()), value=self.algorithm_name,
                          label=T["algorithm"], on_change=set_algorithm).tooltip(
                              texts.HELP["algorithm"])
                ui.input(T["limit"], value=self.limit_text, on_change=set_limit).tooltip(
                    texts.HELP["limit"])
                ui.button(T["solve"], on_click=self.solve)
                ui.button(T["stop"], on_click=self.stop)
                ui.input(T["instance_name"], value=self.instance_name,
                         on_change=lambda e: setattr(self, "instance_name", e.value)).tooltip(
                             texts.HELP["instance_name"])
                ui.button(T["save_instance"], on_click=self.save_instance)
            ui.label(T["solve_state"].format(status=texts.JOB_STATUS[self.last_job_status]))
            if self.last_job_status in {"starting", "running"}:
                ui.spinner()
            if self.result:
                r = self.result
                cards = {
                    "result_status": texts.SOLUTION_STATUS.get(r["status"], r["status"]),
                    "result_cost": _pl(r["cost"]),
                    "result_count": r["n_active"],
                    "result_time": _pl(r["runtime_s"]),
                    "result_validation": T["yes"] if r["validation"]["valid"] else T["no"],
                }
                with ui.row():
                    for key, value in cards.items():
                        with ui.card():
                            ui.label(T[key].format(value=value))
            ranges = ui.switch(T["ranges"], value=self.show_ranges).tooltip(texts.HELP["ranges"])
            plot = VisiblePlotly(self.figure).classes("w-full")

            async def update_map(event: Any) -> None:
                self.show_ranges = event.value
                instance, result = self.preview, self.result
                try:
                    figure = await run.io_bound(instance_figure, instance, result,
                                                show_ranges=event.value)
                    if (self.preview is instance and self.result is result
                            and self.show_ranges == event.value and not plot.is_deleted):
                        self.figure = figure
                        plot.update_figure(figure)
                except (ValueError, KeyError, TypeError) as exc:
                    self.error(exc)
                except Exception:
                    self.unexpected()
            ranges.on_value_change(update_map)

    def random_seed(self) -> None:
        self.form.seed = secrets.randbelow(2**31)
        self.changed()
        self.preview_view.refresh()
