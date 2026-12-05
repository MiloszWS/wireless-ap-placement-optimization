"""Application preferences and workspace selection."""

import copy
import tempfile
from pathlib import Path

from nicegui import Client, app, context, ui
from nicegui.storage import Storage

from wapopt_gui import texts
from wapopt_gui.services.job_runner import get_job_runner
from wapopt_gui.services.results_repository import ResultsRepository
from wapopt_gui.settings import (
    FrontendSettings, Settings, check_writable, load_frontend_settings, save_frontend_settings,
    validate_workspace,
)
from wapopt_gui.wizard import _number

S = texts.SETTINGS


class SettingsScreen:
    def __init__(self, wizard, dark, results_screen):
        self.wizard = wizard
        self.dark = dark
        self.results_screen = results_screen
        self.storage = wizard.storage
        self.dark_switches = []
        defaults = wizard.frontend_settings
        self.draft = dict(self.storage.get("frontend_settings_draft") or {
            "workspace": str(wizard.workspace), "repetitions": str(defaults.repetitions),
            "limit": "" if defaults.time_limit_s is None else str(defaults.time_limit_s),
        })

    def edit(self, key, value):
        self.draft[key] = value or ""
        self.storage["frontend_settings_draft"] = dict(self.draft)

    def set_dark(self, value):
        old = self.wizard.frontend_settings
        if value == old.dark_mode:
            return True
        updated = FrontendSettings(bool(value), old.repetitions, old.time_limit_s)
        try:
            self.check_workspace()
            save_frontend_settings(self.wizard.workspace, updated)
            self.wizard.frontend_settings = updated
            self.dark.set_value(value)
            for switch in getattr(self, "dark_switches", []):
                if switch.value != value:
                    switch.set_value(value)
        except (ValueError, OSError) as exc:
            self.dark.set_value(old.dark_mode)
            self.wizard.error(exc)
            return False
        return True

    def check_workspace(self):
        settings = getattr(app.state, "settings", None)
        if settings is not None and settings.workspace != self.wizard.workspace:
            raise ValueError(S["workspace_changed"])

    def view(self):
        ui.label(texts.PAGES[6]).classes("text-h6")
        def set_dark(event):
            if not self.set_dark(event.value):
                event.sender.set_value(self.wizard.frontend_settings.dark_mode)

        switch = ui.switch(texts.UI["dark"], value=self.wizard.frontend_settings.dark_mode,
                           on_change=set_dark).tooltip(texts.HELP["dark"])
        self.dark_switches.append(switch)
        with ui.row().classes("items-center w-full"):
            self.path_input = ui.input(
                S["workspace"], value=self.draft["workspace"],
                on_change=lambda e: self.edit("workspace", e.value),
            ).classes("grow").tooltip(S["workspace_help"])
            ui.button(S["choose"], on_click=self.choose).tooltip(S["choose_help"])
        port = getattr(app.state, "settings", Settings(self.wizard.workspace)).port
        ui.label(S["port"].format(port=port)).tooltip(S["port_help"])
        ui.label(S["restart"])
        ui.input(S["repetitions"], value=self.draft["repetitions"],
                 on_change=lambda e: self.edit("repetitions", e.value)).tooltip(
                     S["repetitions_help"])
        ui.input(S["limit"], value=self.draft["limit"],
                 on_change=lambda e: self.edit("limit", e.value)).tooltip(S["limit_help"])
        ui.button(S["apply"], on_click=self.apply).tooltip(S["apply_help"])

    def choose(self):
        initial = Path(self.draft["workspace"]).expanduser()
        if not initial.is_dir():
            initial = self.wizard.workspace
        with ui.dialog() as dialog, ui.card():
            @ui.refreshable
            def directories(path):
                ui.label(str(path))
                if path.parent != path:
                    ui.button(S["parent"], on_click=lambda: directories.refresh(path.parent))
                try:
                    children = sorted((p for p in path.iterdir()
                                       if p.is_dir() and not ResultsRepository._is_link(p)),
                                      key=lambda p: p.name.lower())
                    for child in children:
                        ui.button(child.name, on_click=lambda p=child: directories.refresh(p))
                except OSError as exc:
                    ui.label(str(exc)).classes("text-negative")

                def select():
                    self.path_input.set_value(str(path))
                    self.edit("workspace", str(path))
                    dialog.close()

                ui.button(S["select"], on_click=select)

            directories(initial)
        dialog.open()

    async def apply(self):
        try:
            self.check_workspace()
            workspace = validate_workspace(Path(self.draft["workspace"]))
            repetitions = _number(self.draft["repetitions"], integer=True)
            if not 1 <= repetitions <= 100:
                raise ValueError(texts.UI["repetitions_invalid"])
            raw = self.draft["limit"].strip()
            limit = _number(raw) if raw else None
            if limit is not None and limit < 0:
                raise ValueError(texts.UI["parameter_nonnegative"])
            updated = FrontendSettings(self.wizard.frontend_settings.dark_mode, repetitions, limit)
            if workspace == self.wizard.workspace:
                save_frontend_settings(workspace, updated)
                self.wizard.frontend_settings = updated
            else:
                await self.change_workspace(workspace, updated)
            self.storage["frontend_settings_draft"] = dict(self.draft)
            ui.notify(S["saved"], type="positive")
        except (ValueError, OSError, RuntimeError) as exc:
            self.wizard.error(exc)

    async def change_workspace(self, workspace, updated):
        wizard = self.wizard
        screen = wizard.experiment_screen

        def check_clients_and_operations():
            if (wizard.busy or wizard.workspace_operations or screen.navigating
                    or self.results_screen.generating):
                raise ValueError(S["busy"])
            if any(client is not context.client and not client.is_deleted
                   and getattr(getattr(client, "_wapopt_wizard", None), "workspace", None)
                   == wizard.workspace for client in Client.instances.values()):
                raise ValueError(S["other_tabs"])

        check_clients_and_operations()
        runner = get_job_runner(wizard.workspace)
        if any(lock.locked() for lock in runner._locks.values()):
            raise ValueError(S["active"])
        async with runner._locks["experiment"], runner._locks["solve"]:
            if any(runner.snapshot(kind).status in {"starting", "running"}
                   for kind in ("experiment", "solve")):
                raise ValueError(S["active"])
            if await runner.uncertain_running():
                raise ValueError(S["active"])
            check_clients_and_operations()
            load_frontend_settings(workspace)
            repo = ResultsRepository(workspace)
            storage_path = repo._inside(workspace / "data" / "gui_storage", workspace)
            temp_path = repo._inside(workspace / "data" / "gui_temp", workspace)
            storage_path.mkdir(parents=True, exist_ok=True)
            temp_path.mkdir(parents=True, exist_ok=True)
            repo._inside(storage_path, workspace)
            repo._inside(temp_path, workspace)
            check_writable(storage_path)
            check_writable(temp_path)
            new_runner = get_job_runner(workspace)
            save_frontend_settings(workspace, updated)
            save_frontend_settings(wizard.workspace, wizard.frontend_settings,
                                   selected=workspace)
            runner._retired = True
            new_runner._retired = False
            # Keep the current form when switching workspaces, without aliasing the
            # old workspace's state or writing a NiceGUI persistent dictionary.
            new_storage = copy.deepcopy(self.storage)
            app.state.wizard_storage[workspace] = new_storage
            wizard.storage = screen.storage = self.storage = new_storage
            wizard.workspace = workspace
            wizard.form.source_dir = workspace
            wizard.frontend_settings = updated
            wizard.preview = wizard.preview_config = wizard.result = wizard.figure = None
            wizard.file_counts.clear()
            wizard.solve_instance_id = None
            wizard.last_job_status = "idle"
            for key in ("selected_results", "job_directory", "resume_folder", "job_notification"):
                self.storage.pop(key, None)
            screen.workspace = workspace
            screen.state = type(screen.state)()
            screen.job_revision += 1
            screen.folders = []
            screen.revision += 1
            self.results_screen.repo = repo
            self.results_screen.result = None
            self.results_screen.history = []
            Storage.path = storage_path
            tempfile.tempdir = str(temp_path)
            old_settings = app.state.settings
            app.state.settings = Settings(workspace, old_settings.port, old_settings.native)
            wizard.persist()
            screen.estimate_view.refresh()
            screen.folder_view.refresh()
            screen.live_view.refresh()
            self.results_screen.content.refresh()
            wizard.preview_view.refresh()
            wizard.summary.refresh()
            await wizard.restore_csv_count()
