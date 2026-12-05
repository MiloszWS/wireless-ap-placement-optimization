import argparse
import errno
import importlib.util
import socket
import tempfile
from pathlib import Path
from typing import Sequence

from nicegui import app as nicegui_app, context, ui
from nicegui.storage import Storage
from starlette.middleware import Middleware

from wapopt_gui import texts
from wapopt_gui.services.results_repository import ResultsRepository
from wapopt_gui.settings import (
    DEFAULT_WORKSPACE, FrontendSettings, Settings, check_writable, load_frontend_settings,
    selected_workspace, validate_workspace,
)
from wapopt_gui.wizard import Wizard
from wapopt_gui.experiment_screen import ExperimentScreen
from wapopt_gui.results_screen import ResultsScreen
from wapopt_gui.settings_screen import SettingsScreen
from wapopt_gui.upload_limit import MAX_FILE_SIZE, UploadLimitMiddleware

# The limiter must be inside BaseHTTPMiddleware so its receive exception reaches
# Starlette's multipart parser directly and the parser closes its temporary files.
nicegui_app.user_middleware.append(Middleware(UploadLimitMiddleware))


def parse_settings(args: Sequence[str] | None = None) -> Settings:
    parser = argparse.ArgumentParser(description="Start the local wapopt GUI")
    parser.add_argument("--port", type=int, default=8080, help="Local port (1-65535)")
    parser.add_argument("--workspace", type=Path, default=None)
    parser.add_argument("--native", action="store_true", help="Open a native window")
    options = parser.parse_args(args)
    if not 1 <= options.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    workspace = (options.workspace or DEFAULT_WORKSPACE).expanduser()
    if ".." in workspace.parts:
        parser.error("--workspace must not contain '..'")
    workspace = workspace.absolute()
    current = workspace
    while current != current.parent:
        if ResultsRepository._is_link(current):
            parser.error("--workspace must not contain symbolic links")
        current = current.parent
    if workspace.exists() and not workspace.is_dir():
        parser.error("--workspace must be a directory")
    if options.workspace is None:
        try:
            workspace = selected_workspace(workspace)
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
    return Settings(workspace=workspace, port=options.port, native=options.native)


@ui.page("/")
def index() -> None:
    settings = getattr(nicegui_app.state, "settings", Settings(DEFAULT_WORKSPACE))
    wizard = Wizard(settings.workspace)
    context.client._wapopt_wizard = wizard
    settings_error = None
    try:
        wizard.frontend_settings = load_frontend_settings(settings.workspace)
    except (ValueError, OSError) as exc:
        settings_error = str(exc)
        wizard.frontend_settings = FrontendSettings()
    wizard.experiment_screen = ExperimentScreen(wizard)
    results_screen = ResultsScreen(wizard)
    selected_page = wizard.storage.get("selected_page", texts.PAGES[0])
    if selected_page not in texts.PAGES:
        selected_page = texts.PAGES[0]
    dark_value = wizard.frontend_settings.dark_mode
    dark = ui.dark_mode(value=dark_value)
    settings_screen = SettingsScreen(wizard, dark, results_screen)

    def set_dark(event) -> None:
        if not settings_screen.set_dark(event.value):
            event.sender.set_value(wizard.frontend_settings.dark_mode)

    with ui.header().classes("items-center"):
        ui.label(texts.TITLE).classes("text-h5")
        dark_switch = ui.switch(texts.UI["dark"], value=dark_value, on_change=set_dark).tooltip(
            texts.HELP["dark"])
        settings_screen.dark_switches.append(dark_switch)
        ui.button(texts.UI["save"], on_click=wizard.save_settings)
        ui.upload(label=texts.UI["load"], auto_upload=True, max_file_size=MAX_FILE_SIZE,
                  on_upload=wizard.load_settings, on_rejected=wizard.upload_rejected).props(
                      'accept=".json"').on(
                          "failed", wizard.upload_failed,
                          js_handler="({xhr}) => { if (xhr.status === 413) emit(); }")
        ui.button(texts.UI["reset"], on_click=wizard.reset)
    with ui.left_drawer(value=True):
        with ui.tabs().props("vertical").classes("w-full") as tabs:
            for label in texts.PAGES:
                ui.tab(label)
    wizard.tabs = tabs
    if settings_error:
        ui.label(settings_error).classes("text-negative")
    # Cached tab panels leave Plotly components observing detached, hidden divs.
    with ui.tab_panels(tabs, value=selected_page, keep_alive=False,
                       animated=False).classes("w-full"):
        with ui.tab_panel(texts.PAGES[0]):
            wizard.network()
        with ui.tab_panel(texts.PAGES[1]):
            wizard.access_points()
        with ui.tab_panel(texts.PAGES[2]):
            wizard.preview_view()
        with ui.tab_panel(texts.PAGES[3]):
            editor_container = ui.column().classes("w-full")
        with ui.tab_panel(texts.PAGES[4]):
            progress_container = ui.column().classes("w-full")
        with ui.tab_panel(texts.PAGES[5]):
            results_container = ui.column().classes("w-full")
        with ui.tab_panel(texts.PAGES[6]):
            settings_screen.view()
    with ui.footer() as footer:
        wizard.summary()
    footer.set_visibility(selected_page in texts.PAGES[:4])

    built_pages = set()

    def show_page(value: str) -> None:
        if value == texts.PAGES[3] and value not in built_pages:
            built_pages.add(value)
            with editor_container:
                wizard.experiment_screen.editor_view()
            wizard.experiment_screen.editor_built = True
        if value == texts.PAGES[4]:
            if value not in built_pages:
                built_pages.add(value)
                with progress_container:
                    wizard.experiment_screen.progress_view()
            else:
                wizard.experiment_screen.live_view.refresh()
        if value == texts.PAGES[5]:
            if value not in built_pages:
                built_pages.add(value)
                with results_container:
                    results_screen.content()
            ui.timer(0.01, results_screen.load, once=True)

    def select_page(event) -> None:
        wizard.storage["selected_page"] = event.value
        footer.set_visibility(event.value in texts.PAGES[:4])
        show_page(event.value)

    tabs.on_value_change(select_page)
    show_page(selected_page)
    ui.timer(0.5, wizard.poll)
    ui.timer(0.5, wizard.experiment_screen.poll)
    ui.timer(0.5, wizard.experiment_screen.estimate_poll)
    ui.timer(0.1, wizard.experiment_screen.refresh_folders, once=True)
    ui.timer(0.1, wizard.restore_csv_count, once=True)


def main() -> None:
    settings = parse_settings()
    try:
        validate_workspace(settings.workspace)
        load_frontend_settings(settings.workspace)
    except (ValueError, OSError) as exc:
        raise SystemExit(texts.UI["error"].format(error=exc)) from exc
    if settings.native and importlib.util.find_spec("webview") is None:
        raise SystemExit("Native mode requires pywebview: install wapopt-gui[native]")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", settings.port))
        except OSError as exc:
            if exc.errno in (errno.EADDRINUSE, 10048):
                raise SystemExit(
                    f"Port {settings.port} is in use; choose another with --port."
                ) from exc
            raise
    try:
        repo = ResultsRepository(settings.workspace)
        storage_path = repo._inside(settings.workspace / "data" / "gui_storage",
                                    settings.workspace)
        temp_path = repo._inside(settings.workspace / "data" / "gui_temp", settings.workspace)
        storage_path.mkdir(parents=True, exist_ok=True)
        temp_path.mkdir(parents=True, exist_ok=True)
        storage_path = repo._inside(storage_path, settings.workspace)
        temp_path = repo._inside(temp_path, settings.workspace)
        check_writable(storage_path)
        check_writable(temp_path)
    except (ValueError, OSError) as exc:
        raise SystemExit(texts.UI["error"].format(error=exc)) from exc
    nicegui_app.state.settings = settings
    Storage.path = storage_path
    tempfile.tempdir = str(temp_path)
    ui.run(
        host="127.0.0.1",
        port=settings.port,
        title=texts.TITLE,
        native=settings.native,
        reload=False,
    )
