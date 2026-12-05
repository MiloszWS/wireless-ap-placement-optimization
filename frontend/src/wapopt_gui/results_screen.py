"""History and interactive inspection of saved experiment results."""

from __future__ import annotations

import base64
import csv
import html
from collections import defaultdict
from pathlib import Path
from typing import Any

from nicegui import run, ui

from wapopt_gui import texts
from wapopt_gui.components.charts import analyze_results, results_figure
from wapopt_gui.components.visible_plotly import VisiblePlotly
from wapopt_gui.experiment_screen import _open_directory
from wapopt_gui.instance_map import instance_figure
from wapopt_gui.services import backend_api, results_view
from wapopt_gui.services.job_runner import get_job_runner
from wapopt_gui.services.results_repository import ExperimentResults, ResultsRepository
from wapopt_gui.wizard import _pl, workspace_operation

T = texts.UI
R = texts.RESULTS


def _methods(result: ExperimentResults) -> list[str]:
    config = (result.experiment or {}).get("algorithms", [])
    names = [item.get("name") for item in config if isinstance(item, dict)] if (
        isinstance(config, list)) else []
    names += [row.get("algorithm") for row in result.rows]
    return sorted({name for name in names if isinstance(name, str) and name})


def _metadata(result: ExperimentResults) -> str:
    experiment, status = result.experiment or {}, result.status or {}
    sweep = experiment.get("sweep", {})
    return R["metadata"].format(
        status=texts.JOB_STATUS.get(status.get("status"), texts.RESULTS_UNKNOWN),
        runs=len(result.rows), algorithms=", ".join(_methods(result)) or "—",
        sweep=", ".join(sweep) if isinstance(sweep, dict) and sweep else "—",
        start=status.get("started_at") or "—", end=status.get("finished_at") or "—")


def _figure(instance: dict, result: dict | None):
    figure = instance_figure(instance, result)
    for trace in figure.data:
        if trace.name:
            trace.name = html.escape(str(trace.name))
        if trace.text is not None:
            trace.text = [html.escape(str(item)) for item in trace.text]
    return figure


def _column_label(field: str) -> str:
    if field in texts.RESULT_COLUMNS:
        return texts.RESULT_COLUMNS[field]
    if field.startswith("sweep_"):
        key = field.removeprefix("sweep_")
        return texts.RESULT_COLUMN_SWEEP.format(field=texts.UI.get(f"sweep_{key}", key))
    return texts.RESULT_COLUMN_OTHER.format(field=field)


class ResultsScreen:
    def __init__(self, wizard: Any):
        self.wizard = wizard
        self.repo = ResultsRepository(wizard.workspace)
        self.history: list[ExperimentResults] = []
        self.result: ExperimentResults | None = None
        self.query = ""
        self.table_query = ""
        self.groups: dict[str, list] = {}
        self.group = ""
        self.filters: dict[str, str] = {}
        self.algorithms: list[str] = []
        self.axis = "n"
        self.metric = "cost"
        self.kind = "line"
        self.log_time = False
        self.selected_row: dict | None = None
        self.generating = False

    @workspace_operation
    async def load(self) -> None:
        try:
            self.history = await run.io_bound(self.repo.list_experiments)
            path = self.wizard.storage.get("selected_results")
            self.result = next((r for r in self.history if str(r.path) == path), None)
            self._reset_selection()
            self.content.refresh()
        except (OSError, ValueError) as exc:
            self.wizard.error(exc)

    def _reset_selection(self) -> None:
        self.groups = results_view.condition_groups(self.result, self.repo) if self.result else {}
        self.group = next(iter(sorted(self.groups)), "")
        self.filters = {}
        self.algorithms = _methods(self.result) if self.result else []
        self.selected_row = None

    def select(self, result: ExperimentResults) -> None:
        self.result = result
        self.wizard.storage["selected_results"] = str(result.path)
        self._reset_selection()
        self.content.refresh()

    @workspace_operation
    async def delete(self, result: ExperimentResults) -> None:
        try:
            current = await run.io_bound(self.repo.read, result.path)
            state = await run.io_bound(get_job_runner(self.wizard.workspace).snapshot)
            if ((state.directory and Path(state.directory) == result.path
                 and state.status in {"running", "starting"})
                    or (current.status and current.status.get("status") == "running")
                    or (current.status is None
                        and (current.path / ".gui-process.json").exists())):
                raise ValueError(R["delete_running"])
            await run.io_bound(self.repo.delete, result.path)
            if self.result and self.result.path == result.path:
                self.wizard.storage.pop("selected_results", None)
            ui.notify(R["deleted"], type="positive")
            await self.load()
        except (OSError, ValueError) as exc:
            self.wizard.error(exc)

    async def open_folder(self, path: Path) -> None:
        try:
            await run.io_bound(_open_directory, self.wizard.workspace, path)
        except (OSError, ValueError) as exc:
            self.wizard.error(exc)

    @workspace_operation
    async def generate(self) -> None:
        if self.generating or not self.result:
            return
        result = self.result
        self.generating = True
        self.content.refresh()
        try:
            code, output = await results_view.summarize(self.repo, result.path)
            if code:
                raise ValueError(output.strip() or str(code))
            ui.notify(R["generated"], type="positive")
        except (OSError, ValueError) as exc:
            self.wizard.error(ValueError(R["generate_error"].format(error=exc)))
        finally:
            self.generating = False
            self.content.refresh()

    def download(self, *, raw: bool = False) -> None:
        try:
            if not self.result:
                return
            data = results_view.download_csv(self.repo, self.result.path, raw=raw)
            filename = "summary.csv" if raw else "summary_spreadsheet.csv"
            ui.download(data, filename=filename, media_type="text/csv")
        except (OSError, UnicodeError, ValueError, csv.Error) as exc:
            self.wizard.error(exc)

    def set_option(self, name: str, value: Any) -> None:
        setattr(self, name, value)
        if name == "group":
            self.filters = {}
        self.content.refresh()

    def set_filter(self, field: str, value: str) -> None:
        self.filters[field] = value
        self.content.refresh()

    def search_history(self, value: str) -> None:
        self.query = value
        self.history_view.refresh()

    def filtered_rows(self) -> list[dict]:
        return [row for row in self.groups.get(self.group, [])
                if all(not value or row.get(field, "") == value
                       for field, value in self.filters.items())]

    def row_clicked(self, event: Any) -> None:
        data = event.args
        if not isinstance(data, dict):
            return
        index = data.get("_row_index")
        if type(index) is int and self.result and 0 <= index < len(self.result.rows):
            self.selected_row = self.result.rows[index]
            self.map_view.refresh()

    @ui.refreshable
    def content(self) -> None:
        ui.label(R["history"]).classes("text-h6")
        ui.input(R["search"], value=self.query, on_change=lambda e: self.search_history(
            e.value or "")).classes("w-full")
        ui.button(R["refresh"], on_click=self.load)
        self.history_view()
        if not self.result:
            path = self.wizard.storage.get("selected_results")
            if path:
                ui.label(T["selected_results"].format(path=path))
            return
        result = self.result
        ui.label(R["details"]).classes("text-h6")
        ui.label(T["selected_results"].format(path=result.path))
        ui.label(_metadata(result))
        if result.partial:
            ui.label(texts.RESULTS_PARTIAL).classes("text-warning")
        if result.errors:
            ui.label(texts.RESULTS_CORRUPT).classes("text-negative")
            for error in result.errors:
                ui.label(error).classes("text-negative")
        if self.groups:
            self.analysis_view(result)
        else:
            ui.label(R["excluded"].format(count=len(result.rows))).classes("text-warning")
        self.table_view(result)
        self.map_view()
        self.files_view(result)

    @ui.refreshable
    def history_view(self) -> None:
        if not self.history:
            ui.label(R["empty"])
        for result in self.history:
            if self.query.casefold() not in (str(result.path) + " " + _metadata(result)).casefold():
                continue
            with ui.card().classes("w-full"):
                ui.label(str(result.path)).classes("text-subtitle1")
                ui.label(_metadata(result))
                if result.partial:
                    ui.label(texts.RESULTS_PARTIAL).classes("text-warning")
                if result.errors:
                    ui.label(texts.RESULTS_CORRUPT).classes("text-negative")
                    for error in result.errors:
                        ui.label(error).classes("text-negative")
                if result.deletion_error:
                    ui.label(result.deletion_error).classes("text-warning")
                with ui.row():
                    ui.button(R["open"], on_click=lambda r=result: self.select(r))
                    ui.button(T["open_folder"], on_click=lambda r=result: self.open_folder(r.path))
                    if not result.deletion_error:
                        with ui.dialog() as dialog, ui.card():
                            ui.label(R["delete_confirm"])
                            with ui.row():
                                async def confirm(r=result, d=dialog):
                                    d.close()
                                    await self.delete(r)
                                ui.button(T["confirm"], on_click=confirm)
                                ui.button(T["cancel"], on_click=dialog.close)
                        ui.button(T["delete"], on_click=dialog.open)

    def analysis_view(self, result: ExperimentResults) -> None:
        ui.label(R["group_note"])
        ui.select({key: key for key in sorted(self.groups)}, value=self.group, label=R["group"],
                  on_change=lambda e: self.set_option("group", e.value)).classes("w-full")
        excluded = len(result.rows) - sum(map(len, self.groups.values()))
        if excluded:
            ui.label(R["excluded"].format(count=excluded)).classes("text-warning")
        group_rows = self.groups[self.group]
        fields = ["scenario", "distribution", "n", "m"]
        fields += sorted({key for row in group_rows for key in row if key.startswith("sweep_")})
        with ui.row().classes("w-full"):
            for field in fields:
                values = sorted({row.get(field, "") for row in group_rows})
                options = {"": R["all"], **{v: v for v in values if v}}
                ui.select(options, value=self.filters.get(field, ""),
                          label=R["filter"].format(field=texts.CHART.get(field, field)),
                          on_change=lambda e, f=field: self.set_filter(f, e.value or ""))
        methods = _methods(result)
        ui.select(methods, value=self.algorithms, multiple=True, label=R["methods"],
                  on_change=lambda e: self.set_option("algorithms", e.value or [])).classes(
                      "w-full")
        if not self.algorithms:
            ui.label(R["no_methods"]).classes("text-warning")
            return
        rows = self.filtered_rows()
        ui.label(R["cards"]).classes("text-h6")
        buckets: dict[tuple, list] = defaultdict(list)
        for row in rows:
            buckets[tuple((f, row.get(f, "")) for f in fields)].append(row)
        for conditions, bucket in sorted(buckets.items()):
            ui.label(" · ".join(f"{texts.CHART.get(k, k)}: {v}" for k, v in conditions if v))
            analysis = analyze_results(bucket, self.algorithms)
            with ui.row().classes("w-full"):
                for card in analysis.cards:
                    with ui.card():
                        ui.label(card.algorithm).classes("text-subtitle1")
                        ui.label(R["card"].format(
                            runs=card.runs, valid=_pl(card.valid_pct), failures=card.failures,
                            missing=card.missing, cost=_pl(card.median_cost),
                            cost_n=card.cost_samples, time=_pl(card.median_runtime_s),
                            time_n=card.runtime_samples, timeouts=card.timeouts))
        axes = ["n", "m"] + [f for f in fields if f.startswith("sweep_")]
        if self.axis not in axes:
            self.axis = "n"
        with ui.row():
            ui.select({a: texts.CHART.get(a, a) for a in axes}, value=self.axis, label=R["axis"],
                      on_change=lambda e: self.set_option("axis", e.value))
            ui.select({m: texts.CHART[m] for m in
                       ("cost", "n_active", "runtime_s", "gap_pct", "valid")},
                      value=self.metric, label=R["metric"],
                      on_change=lambda e: self.set_option("metric", e.value))
            if self.metric != "valid":
                ui.select({"line": R["line"], "box": R["box"]}, value=self.kind,
                          label=R["kind"], on_change=lambda e: self.set_option("kind", e.value))
            if self.metric == "runtime_s":
                ui.switch(R["log"], value=self.log_time,
                          on_change=lambda e: self.set_option("log_time", e.value))
        analysis = analyze_results(rows, self.algorithms)
        kind = "bar" if self.metric == "valid" else self.kind
        VisiblePlotly(results_figure(analysis, x=self.axis, metric=self.metric, kind=kind,
                                 log_time=self.log_time and self.metric == "runtime_s")).classes(
                                     "w-full")
        ui.label(R["failure"]).classes("text-h6")
        VisiblePlotly(results_figure(analysis, x=self.axis, metric="valid", kind="failure")).classes(
            "w-full")

    def table_view(self, result: ExperimentResults) -> None:
        ui.label(R["table"]).classes("text-h6")
        ui.label(R["table_note"])
        def update_search(event: Any) -> None:
            self.table_query = event.value or ""
            grid.run_grid_method("setGridOption", "quickFilterText", self.table_query)

        ui.input(R["table_search"], value=self.table_query,
                 on_change=update_search).classes("w-full")
        fields = list(dict.fromkeys(k for row in result.rows for k in row))
        columns = [{"field": field, "headerName": _column_label(field),
                    "sortable": True, "filter": True,
                    **({"cellClassRules": {
                        "text-positive": "value === 'optimal' || value === 'feasible'",
                        "text-negative": "value === 'error' || value === 'timeout' || "
                                         "value === 'no_solution' || value === 'infeasible'",
                    }} if field == "status" else {})} for field in fields]
        rows = [{**row, "_row_index": i} for i, row in enumerate(result.rows)]
        grid = ui.aggrid({"columnDefs": columns, "rowData": rows,
                          "quickFilterText": self.table_query,
                          "localeText": texts.AG_GRID_PL,
                          "suppressFieldDotNotation": True,
                          "pagination": True, "paginationPageSize": 20},
                         auto_size_columns=False).classes("w-full h-96")
        grid.on("cellClicked", self.row_clicked, js_handler="(e) => emit(e.data)")

    @ui.refreshable
    def map_view(self) -> None:
        ui.label(R["map"]).classes("text-h6")
        if not self.selected_row or not self.result:
            ui.label(R["map_hint"])
            return
        row, result = self.selected_row, self.result
        key = row.get("instance_key", "")
        raw = result.instances.get(f"{key}.json")
        if not key or not raw or raw.get("instance_id") != row.get("instance_id"):
            ui.label(R["map_missing"]).classes("text-warning")
            return
        try:
            instance = backend_api.normalize_instance(raw)
            ui.label(R["map_data"].format(
                instance=row.get("instance_id", "—"), algorithm=row.get("algorithm", "—"),
                seed=row.get("seed", "—"), n=row.get("n", "—"), m=row.get("m", "—"),
                distribution=row.get("distribution", "—"), status=row.get("status", "—")))
            ui.label(R["comparison"]).classes("text-h6")
            matching = [r for r in result.rows if r.get("instance_key") == key]
            with ui.row().classes("w-full no-wrap overflow-auto"):
                for algorithm in _methods(result):
                    method_rows = [r for r in matching if r.get("algorithm") == algorithm]
                    run_row = method_rows[0] if len(method_rows) == 1 else {}
                    stored = result.runs.get(f"{key}-{algorithm}.json")
                    with ui.card().classes("min-w-96 flex-1"):
                        ui.label(algorithm)
                        solution = None
                        if not run_row:
                            ui.label(R["ambiguous_run"])
                        if (run_row and stored
                                and run_row.get("instance_id") == row.get("instance_id")
                                and stored.get("instance_id") == row.get("instance_id")
                                and stored.get("algorithm") == algorithm
                                and isinstance(stored.get("stats"), dict)
                                and stored["stats"].get("instance_key") == key
                                and stored["stats"].get("run_id") == run_row.get("run_id")
                                and stored.get("solution")):
                            report = backend_api.solution_report(instance, stored)
                            if report["valid"]:
                                solution = {**stored, "validation": report}
                        if solution is None:
                            ui.label(R["no_solution"])
                        VisiblePlotly(_figure(instance, solution)).classes("w-full")
        except (ValueError, KeyError, TypeError, ArithmeticError, IndexError) as exc:
            ui.label(R["map_invalid"].format(error=exc)).classes("text-negative")

    def files_view(self, result: ExperimentResults) -> None:
        ui.label(R["files"]).classes("text-h6")
        try:
            paths = results_view.artifacts(self.repo, result.path)
        except (OSError, ValueError) as exc:
            ui.label(T["error"].format(error=exc)).classes("text-negative")
            return
        for path in paths:
            with ui.row().classes("items-center"):
                ui.label(str(path))
                ui.button(R["copy"], on_click=lambda p=path: ui.clipboard.write(str(p)))
        with ui.row():
            ui.button(R["download"], on_click=lambda: self.download())
            ui.button(R["download_raw"], on_click=lambda: self.download(raw=True))
            ui.button(R["copy"], on_click=lambda: ui.clipboard.write(str(result.path)))
            ui.button(T["open_folder"], on_click=lambda: self.open_folder(result.path))
            button = ui.button(R["generate"], on_click=self.generate)
            button.set_enabled(not self.generating)
        ui.label(R["csv_note"])
        if self.generating:
            ui.label(R["generating"])
        ui.label(R["gallery"]).classes("text-h6")
        try:
            images = results_view.pngs(self.repo, result.path)
            if not images:
                ui.label(R["no_png"])
            for path, data in images:
                ui.label(str(path))
                ui.image("data:image/png;base64," + base64.b64encode(data).decode("ascii")).classes(
                    "w-full")
        except (OSError, ValueError) as exc:
            ui.label(T["error"].format(error=exc)).classes("text-negative")
