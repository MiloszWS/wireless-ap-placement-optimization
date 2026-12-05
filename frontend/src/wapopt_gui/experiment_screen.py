"""Experiment editor and live view backed by the server's job runner."""

from __future__ import annotations

import asyncio
import copy
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

from nicegui import run, ui

from wapopt_gui import texts
from wapopt_gui.components.visible_plotly import VisiblePlotly
from wapopt_gui.services import backend_api
from wapopt_gui.services.job_runner import JobState, get_job_runner
from wapopt_gui.services.results_repository import ResultsRepository
from wapopt_gui.state.estimates import estimate_experiment
from wapopt_gui.state.experiment_editor import ExperimentEditor, generate_range
from wapopt_gui.state.form_model import ExperimentForm
from wapopt_gui.wizard import _number, _pl, workspace_operation

T = texts.UI
PARAMETER_LABELS = {key: T[f"sweep_{key}"] for key in (
    "none", "density", "users", "area", "candidates", "spacing", "sigma", "share",
)}
PARAM_FIELDS = ("node_limit", "max_candidates", "max_iterations", "max_pair_moves")
PRESET_AREAS = {"micro": "45x30", "small": "60x45", "medium": "150x105",
                "large": "300x210"}


def default_draft(repetitions: int = 20, time_limit_s: float | None = None) -> dict[str, Any]:
    editor = ExperimentEditor()
    return {
        "name": editor.name, "parameter": editor.parameter, "values": [],
        "distributions": editor.distributions, "seed_start": str(editor.seed_start),
        "distributions_explicit": False,
        "seed_count": str(repetitions), "algorithms": editor.algorithms,
        "limit_enabled": time_limit_s is not None,
        "limit": "" if time_limit_s is None else str(time_limit_s),
        "range_start": "", "range_end": "",
        "range_step": "", "new_value": "",
    }


def editor_from_draft(draft: dict[str, Any]) -> ExperimentEditor:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", draft["name"]):
        raise ValueError(T["name_invalid"])
    seed_start = _number(str(draft["seed_start"]), integer=True)
    if seed_start < 0:
        raise ValueError(T["seed_start_invalid"])
    algorithms = {}
    for name, raw in draft["algorithms"].items():
        params = {}
        for key, value in raw.items():
            if value is None or value == "":
                continue
            params[key] = value if key == "criterion" else _number(str(value), integer=True)
            if key != "criterion" and params[key] < 0:
                raise ValueError(T["parameter_nonnegative"])
        algorithms[name] = params
    limit = None
    if draft["limit_enabled"]:
        if not str(draft["limit"]).strip():
            raise ValueError(T["limit_required"])
        limit = _number(str(draft["limit"]))
        if limit < 0:
            raise ValueError(T["parameter_nonnegative"])
    return ExperimentEditor(
        name=draft["name"], parameter=draft["parameter"],
        values=list(draft["values"]), distributions=list(draft["distributions"]),
        seed_start=seed_start,
        seed_count=_number(str(draft["seed_count"]), integer=True),
        algorithms=algorithms, time_limit_s=limit,
    )


def draft_from_config(config: dict[str, Any]) -> dict[str, Any]:
    """Reject configurations that cannot be represented without losing information."""
    draft = default_draft()
    draft.update(name=config["name"], seed_start=str(config["seeds"]["start"]),
                 seed_count=str(config["seeds"]["count"]))
    algorithms = {}
    limit = config.get("time_limit_s")
    for algorithm in config["algorithms"]:
        params = dict(algorithm.get("params", {}))
        if "time_limit_s" in params:
            limit = params.pop("time_limit_s")
        if set(params) - {*PARAM_FIELDS, "criterion"}:
            raise ValueError(T["unsupported_editor"])
        algorithms[algorithm["name"]] = {k: "" if v is None else str(v)
                                          for k, v in params.items()}
    draft["algorithms"] = algorithms
    draft["limit_enabled"] = limit is not None
    draft["limit"] = "" if limit is None else str(limit)
    sweep = dict(config.get("sweep", {}))
    distribution = sweep.pop("users.distribution.mode", None)
    draft["distributions"] = distribution or [config["base_scenario"]["users"]["distribution"]["mode"]]
    draft["distributions_explicit"] = True
    if len(sweep) > 1:
        raise ValueError(T["unsupported_editor"])
    if sweep:
        key, values = next(iter(sweep.items()))
        if key == "users.count":
            modes = {v.get("mode") for v in values if isinstance(v, dict)}
            if len(modes) != 1 or len([v for v in values if isinstance(v, dict)]) != len(values):
                raise ValueError(T["unsupported_editor"])
            mode = modes.pop()
            parameter, attr = (("density", "density_per_100m2") if mode == "density"
                               else ("users", "n") if mode == "fixed" else (None, None))
            if parameter is None or any(set(v) != {"mode", attr} for v in values):
                raise ValueError(T["unsupported_editor"])
            converted = [str(v[attr]) for v in values]
        elif key == "candidates.placement":
            modes = {v.get("mode") for v in values if isinstance(v, dict)}
            if len(modes) != 1 or len([v for v in values if isinstance(v, dict)]) != len(values):
                raise ValueError(T["unsupported_editor"])
            mode = modes.pop()
            parameter, attr = (("candidates", "count") if mode == "random"
                               else ("spacing", "spacing_m") if mode == "grid" else (None, None))
            if parameter is None or any(set(v) != {"mode", attr} for v in values):
                raise ValueError(T["unsupported_editor"])
            converted = [str(v[attr]) for v in values]
        elif key == "area":
            base = config["base_scenario"]["area"]
            if any(not isinstance(v, dict) or set(v) - {"width_m", "height_m"} for v in values):
                raise ValueError(T["unsupported_editor"])
            parameter = "area"
            converted = [f'{v.get("width_m", base["width_m"])}x'
                         f'{v.get("height_m", base["height_m"])}' for v in values]
        elif key in ("users.distribution.sigma_m", "users.distribution.cluster_share"):
            parameter = "sigma" if key.endswith("sigma_m") else "share"
            converted = [str(v if parameter == "sigma" else v * 100) for v in values]
        else:
            raise ValueError(T["unsupported_editor"])
        draft.update(parameter=parameter, values=converted)
    return draft


def _build(draft: dict[str, Any], scenario: dict[str, Any], workspace: Path,
           file_counts: dict[Path, int]) -> tuple[dict[str, Any], Any]:
    config = editor_from_draft(draft).to_dict(scenario, source_dir=workspace)
    form = ExperimentForm.from_dict(config, source_dir=workspace)
    return config, estimate_experiment(form, file_counts=file_counts)


def _open_directory(workspace: Path, directory: Path) -> None:
    repo = ResultsRepository(workspace)
    path = repo._inside(directory, repo.results_dir)
    if not path.is_dir():
        raise ValueError(T["results_unavailable"])
    if os.name == "nt":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


class ExperimentScreen:
    def __init__(self, wizard: Any):
        self.wizard = wizard
        self.storage = wizard.storage
        self.workspace = wizard.workspace
        defaults = getattr(wizard, "frontend_settings", None)
        draft = (default_draft(defaults.repetitions, defaults.time_limit_s)
                 if defaults else default_draft())
        self.draft = copy.deepcopy(self.storage.get("experiment_draft") or draft)
        if not self.draft.get("distributions_explicit", False):
            self.draft["distributions"] = [wizard.form.distribution.mode]
        if "experiment_draft" not in self.storage:
            self.storage["experiment_draft"] = copy.deepcopy(self.draft)
        self.state = JobState()
        self.folders: list[str] = []
        self.estimate = None
        self.estimate_error = None
        self.revision = 0
        self.estimated_revision = -1
        self.poll_task: asyncio.Task | None = None
        self.job_revision = 0
        self.poll_revision = 0
        self.polling = False
        self.estimating = False
        self.navigating = False
        self.editor_built = False

    def changed(self, *, refresh: bool = False) -> None:
        self.storage["experiment_draft"] = copy.deepcopy(self.draft)
        self.storage["experiment_edited"] = True
        self.revision += 1
        self.wizard.summary.refresh()
        if refresh:
            self.editor_view.refresh()

    def set_value(self, key: str, value: Any, *, refresh: bool = False) -> None:
        if key == "parameter":
            old = "powtorzenia" if self.draft["parameter"] == "none" else self.draft["parameter"]
            if self.draft["name"] == f"{date.today():%Y%m%d}_{old}":
                suffix = "powtorzenia" if value == "none" else value
                self.draft["name"] = f"{date.today():%Y%m%d}_{suffix}"
        self.draft[key] = value
        self.changed(refresh=refresh)

    def set_algorithm(self, name: str, enabled: bool) -> None:
        if enabled:
            self.draft["algorithms"][name] = {}
        else:
            self.draft["algorithms"].pop(name, None)
        self.changed(refresh=True)

    def set_param(self, name: str, key: str, value: str | None) -> None:
        self.draft["algorithms"][name][key] = value
        self.changed()

    def set_distribution(self, name: str, enabled: bool) -> None:
        self.draft["distributions_explicit"] = True
        selected = self.draft["distributions"]
        if enabled and name not in selected:
            selected.append(name)
        elif not enabled and name in selected:
            selected.remove(name)
        self.changed()

    def add_value(self, value: str) -> None:
        value = value.strip()
        if not value:
            self.wizard.error(ValueError(T["values_required"]))
            return
        self.draft["values"].append(value)
        self.draft["new_value"] = ""
        self.changed(refresh=True)

    def remove_value(self, index: int) -> None:
        self.draft["values"].pop(index)
        self.changed(refresh=True)

    def add_range(self) -> None:
        try:
            values = generate_range(self.draft["range_start"], self.draft["range_end"],
                                    self.draft["range_step"])
            self.draft["values"].extend(values)
            self.changed(refresh=True)
        except ValueError as exc:
            self.wizard.error(exc)

    @ui.refreshable
    def editor_view(self) -> None:
        d = self.draft
        ui.label(texts.PAGES[3]).classes("text-h6")
        ui.input(T["exp_name"], value=d["name"],
                 on_change=lambda e: self.set_value("name", e.value)).tooltip(T["exp_name"])
        ui.select(PARAMETER_LABELS, value=d["parameter"], label=T["sweep_parameter"],
                  on_change=lambda e: self.set_value("parameter", e.value, refresh=True)).tooltip(
                      T["sweep_parameter"])
        if d["parameter"] != "none":
            with ui.row():
                ui.input(T["sweep_value"], value=d["new_value"],
                         on_change=lambda e: self.set_value("new_value", e.value)).tooltip(
                             T["sweep_value"])
                ui.button(T["add_value"], on_click=lambda: self.add_value(d["new_value"]))
            with ui.row():
                for i, value in enumerate(d["values"]):
                    ui.chip(value, removable=True,
                            on_value_change=lambda e, i=i: self.remove_value(i)
                            if not e.value else None)
            if d["parameter"] == "area":
                ui.label(T["range_area"])
                with ui.row():
                    for name, value in PRESET_AREAS.items():
                        ui.button(T[name], on_click=lambda value=value: self.add_value(value))
            else:
                with ui.row():
                    for key in ("range_start", "range_end", "range_step"):
                        ui.input(T[key], value=d[key],
                                 on_change=lambda e, key=key: self.set_value(key, e.value)).tooltip(
                                     T[key])
                    ui.button(T["generate_range"], on_click=self.add_range)
        ui.label(T["distribution"])
        with ui.row():
            for name in ("uniform", "clustered"):
                ui.checkbox(T[name], value=name in d["distributions"],
                            on_change=lambda e, name=name: self.set_distribution(
                                name, e.value)).tooltip(texts.HELP["distribution"])
        with ui.row():
            def repetition_changed(event: Any) -> None:
                self.set_value("seed_count", event.value)
                try:
                    value = _number(str(event.value), integer=True)
                    if 1 <= value <= 100 and slider.value != value:
                        slider.set_value(value)
                except ValueError:
                    pass

            repetition = ui.input(T["repetitions"], value=d["seed_count"],
                                  on_change=repetition_changed).tooltip(T["repetitions_help"])
            try:
                slider_value = max(1, min(100, _number(str(d["seed_count"]), integer=True)))
            except ValueError:
                slider_value = 20
            slider = ui.slider(min=1, max=100, step=1, value=slider_value,
                               on_change=lambda e: repetition.set_value(str(e.value))).classes(
                                   "w-40").tooltip(T["repetitions_help"])
            ui.input(T["seed_start"], value=d["seed_start"],
                     on_change=lambda e: self.set_value("seed_start", e.value)).tooltip(
                         texts.HELP["seed"])
        ui.label(T["algorithms"]).classes("text-h6")
        with ui.row().classes("w-full"):
            for name in backend_api.algorithm_names():
                with ui.card():
                    selected = name in d["algorithms"]
                    ui.checkbox(name, value=selected,
                                on_change=lambda e, name=name: self.set_algorithm(
                                    name, e.value)).tooltip(texts.HELP["algorithm"])
                    ui.label(texts.ALGORITHM_COMPLEXITY.get(name, T["unknown_algorithm"]))
                    if selected:
                        with ui.expansion(T["advanced"]):
                            params = d["algorithms"][name]
                            ui.select({"": T["criterion_default"], "users": T["criterion_users"],
                                       "demand": T["criterion_demand"]},
                                      label=T["criterion"], value=params.get("criterion", ""),
                                      on_change=lambda e, name=name: self.set_param(
                                          name, "criterion", e.value)).tooltip(T["criterion"])
                            for key in PARAM_FIELDS:
                                ui.input(T[key], value=str(params.get(key, "")),
                                         on_change=lambda e, name=name, key=key: self.set_param(
                                             name, key, e.value)).tooltip(T[key])
        ui.switch(T["limit_enabled"], value=d["limit_enabled"],
                  on_change=lambda e: self.set_value("limit_enabled", e.value,
                                                     refresh=True)).tooltip(texts.HELP["limit"])
        if d["limit_enabled"]:
            ui.input(T["limit"], value=d["limit"],
                     on_change=lambda e: self.set_value("limit", e.value)).tooltip(
                         texts.HELP["limit"])
        else:
            ui.label(T["no_limit"])
        self.estimate_view()
        ui.button(T["start_experiment"], on_click=self.start)

    @ui.refreshable
    def estimate_view(self) -> None:
        if self.estimate_error:
            ui.label(T["error"].format(error=self.estimate_error)).classes("text-negative")
        if self.estimate is not None:
            est = self.estimate
            ui.label(T["experiment_estimate"].format(combinations=est.combinations,
                     instances=est.instances, runs=est.runs))
            for warning in est.warnings:
                ui.label(warning).classes("text-warning")
        ui.label(T["results_location"].format(path=self.workspace / "results"))

    async def estimate_poll(self) -> None:
        if self.estimating or self.estimated_revision == self.revision:
            return
        self.estimating = True
        revision = self.revision
        try:
            scenario = self.wizard.safe_scenario()
            _, estimate = await run.io_bound(_build, copy.deepcopy(self.draft), scenario,
                                              self.workspace, dict(self.wizard.file_counts))
            if revision == self.revision:
                self.estimate, self.estimate_error = estimate, None
        except (ValueError, OSError, ArithmeticError, TypeError) as exc:
            if revision == self.revision:
                self.estimate, self.estimate_error = None, str(exc)
        except Exception:
            self.wizard.unexpected()
        finally:
            self.estimated_revision = revision
            self.estimating = False
            self.estimate_view.refresh()

    @workspace_operation
    async def start(self) -> None:
        if self.navigating:
            return
        self.navigating = True
        try:
            runner = get_job_runner(self.workspace)
            if self.state.status in {"starting", "running"}:
                raise ValueError(T["job_running"])
            draft, scenario = copy.deepcopy(self.draft), self.wizard.safe_scenario()
            config = await run.io_bound(
                lambda: editor_from_draft(draft).to_dict(scenario, source_dir=self.workspace))
            if draft != self.draft or scenario != self.wizard.safe_scenario():
                raise ValueError(T["form_changed"])
            self.job_revision += 1
            self.state = await runner.start(config)
            self.storage.pop("job_directory", None)
            self.storage["experiment"] = config
            self.wizard.experiment = config
            self.storage["experiment_edited"] = True
            self.wizard.tabs.set_value(texts.PAGES[4])
        except RuntimeError as exc:
            self.wizard.error(ValueError(T["job_running"] if "already running" in str(exc)
                                         else str(exc)))
        except (ValueError, OSError) as exc:
            self.wizard.error(exc)
        except Exception:
            self.wizard.unexpected()
        finally:
            self.navigating = False

    @workspace_operation
    async def resume(self) -> None:
        if self.navigating:
            return
        self.navigating = True
        try:
            folder = self.storage.get("resume_folder")
            if not folder:
                raise ValueError(T["folder_required"])
            self.job_revision += 1
            self.state = await get_job_runner(self.workspace).resume(Path(folder))
            if self.state.directory:
                self.storage["job_directory"] = str(self.state.directory)
            self.wizard.tabs.set_value(texts.PAGES[4])
        except RuntimeError as exc:
            self.wizard.error(ValueError(T["job_running"] if "already running" in str(exc)
                                         else str(exc)))
        except (ValueError, OSError) as exc:
            self.wizard.error(exc)
        except Exception:
            self.wizard.unexpected()
        finally:
            self.navigating = False

    async def stop(self) -> None:
        try:
            self.job_revision += 1
            self.state = await get_job_runner(self.workspace).stop()
            if self.wizard.tabs.value == texts.PAGES[4]:
                self.live_view.refresh()
        except (ValueError, OSError, RuntimeError) as exc:
            self.wizard.error(exc)
        except Exception:
            self.wizard.unexpected()

    @workspace_operation
    async def refresh_folders(self) -> None:
        try:
            uncertain = await get_job_runner(self.workspace).uncertain_running()
            if uncertain:
                ui.notify(T["recovery_uncertain"].format(path=uncertain[0]), type="warning")
            results = await run.io_bound(ResultsRepository(self.workspace).list_experiments)
            self.folders = [str(r.path) for r in results if r.status
                            and r.status["status"] in {"cancelled", "failed"}]
            self.folder_view.refresh()
        except (ValueError, OSError) as exc:
            self.wizard.error(exc)
        except Exception:
            self.wizard.unexpected()

    async def poll(self) -> None:
        if self.polling:
            return
        self.polling = True
        try:
            if self.poll_task is None:
                self.poll_revision = self.job_revision
                self.poll_task = asyncio.create_task(
                    asyncio.to_thread(get_job_runner(self.workspace).snapshot))
            try:
                state = await asyncio.wait_for(asyncio.shield(self.poll_task), timeout=0.4)
            except asyncio.TimeoutError:
                if not self.storage.get("snapshot_timeout"):
                    ui.notify(T["snapshot_timeout"], type="warning")
                    self.storage["snapshot_timeout"] = True
                return
            finally:
                if self.poll_task.done():
                    self.poll_task = None
            if self.poll_revision != self.job_revision:
                return
            self.storage["snapshot_timeout"] = False
            self.state = state
            if state.directory:
                self.storage["job_directory"] = str(state.directory)
            marker = f"{state.started_at}:{state.status}"
            if state.status in {"finished", "failed", "cancelled"}:
                if self.storage.get("job_notification") != marker:
                    self.storage["job_notification"] = marker
                    ui.notify(T["job_notification"].format(status=texts.JOB_STATUS[state.status]),
                              type="negative" if state.status == "failed" else "positive")
            if self.wizard.tabs.value == texts.PAGES[4]:
                self.live_view.refresh()
            if hasattr(self, "stop_button") and not self.stop_button.is_deleted:
                self.stop_button.set_enabled(state.status in {"running", "starting"})
        except Exception:
            self.wizard.unexpected()
        finally:
            self.polling = False

    def select_results(self) -> None:
        path = self.state.directory or self.storage.get("job_directory")
        if not path:
            self.wizard.error(ValueError(T["results_unavailable"]))
            return
        self.storage["selected_results"] = str(path)
        self.results_selection.refresh()
        self.wizard.tabs.set_value(texts.PAGES[5])

    @ui.refreshable
    def results_selection(self) -> None:
        if self.storage.get("selected_results"):
            ui.label(T["selected_results"].format(path=self.storage["selected_results"]))

    async def open_folder(self) -> None:
        try:
            path = self.state.directory or self.storage.get("job_directory")
            if not path:
                raise ValueError(T["results_unavailable"])
            await run.io_bound(_open_directory, self.workspace, Path(path))
        except (ValueError, OSError) as exc:
            self.wizard.error(exc)
        except Exception:
            self.wizard.unexpected()

    @ui.refreshable
    def progress_view(self) -> None:
        ui.label(texts.PAGES[4]).classes("text-h6")
        self.live_view()
        with ui.row():
            with ui.dialog() as dialog, ui.card():
                ui.label(T["confirm_stop"])
                with ui.row():
                    async def confirm_stop() -> None:
                        dialog.close()
                        await self.stop()

                    ui.button(T["confirm"], on_click=confirm_stop)
                    ui.button(T["cancel"], on_click=dialog.close)
            self.stop_button = ui.button(T["stop"], on_click=dialog.open)
            self.stop_button.set_enabled(self.state.status in {"running", "starting"})
            ui.button(T["refresh_folders"], on_click=self.refresh_folders)
            ui.button(T["resume"], on_click=self.resume)
            ui.button(T["open_folder"], on_click=self.open_folder)
            ui.button(T["show_results"], on_click=self.select_results)
        self.folder_view()

    @ui.refreshable
    def folder_view(self) -> None:
        options = {path: path for path in self.folders}
        selected = self.storage.get("resume_folder")
        if selected and selected not in options:
            options[selected] = selected
        ui.select(options, value=selected, label=T["resume_folder"],
                  on_change=lambda e: self.storage.update(resume_folder=e.value)).classes(
                      "w-full").tooltip(T["resume_folder"])

    @ui.refreshable
    def live_view(self) -> None:
        state = self.state
        ui.label(T["solve_state"].format(status=texts.JOB_STATUS.get(state.status, T["unknown"])))
        if state.error:
            ui.label(T["job_error"].format(error=state.error)).classes("text-negative")
        total, done = state.total_runs, state.completed_runs
        fraction = min(1.0, done / total) if total else 0
        ui.linear_progress(value=fraction, size="24px").classes("w-full")
        ui.label(T["progress"].format(done=done, total=total, percent=_pl(fraction * 100)))
        ui.label(T["elapsed"].format(time=_pl(state.elapsed_s),
                                     eta=_pl(state.remaining_estimate_s)))
        if state.current:
            ui.label(T["current_run"].format(instance=state.current.get("instance_id", "?"),
                     algorithm=state.current.get("algorithm", "?"), time=_pl(state.current_elapsed_s)))
        else:
            ui.label(T["no_current_run"])
        ui.label(T["status_counts"])
        with ui.row():
            for status in ("optimal", "feasible", "no_solution", "infeasible", "timeout", "error"):
                ui.label(f'{texts.SOLUTION_STATUS[status]}: {state.counts.get(status, 0)}')
        ui.label(T["runtimes"])
        runtimes = state.runtimes[-200:]
        VisiblePlotly({"data": [{"type": "scatter", "mode": "lines+markers",
                             "x": list(range(len(state.runtimes) - len(runtimes) + 1,
                                             len(state.runtimes) + 1)),
                             "y": runtimes, "name": T["runtimes"]}],
                   "layout": {"height": 200, "margin": {"t": 10}}}).classes("w-full")
        if state.status in {"running", "starting", "cancelled", "failed"} and state.directory:
            ui.label(texts.RESULTS_PARTIAL).classes("text-warning")
        path = state.directory or self.storage.get("job_directory")
        if path:
            ui.label(T["results_location"].format(path=path))
        ui.label(T["log"])
        ui.button(T["copy_log"], on_click=lambda: ui.clipboard.write("\n".join(reversed(state.log))))
        with ui.scroll_area().classes("w-full h-48"):
            for line in reversed(state.log[-500:]):
                ui.label(line).classes("whitespace-pre-wrap")
