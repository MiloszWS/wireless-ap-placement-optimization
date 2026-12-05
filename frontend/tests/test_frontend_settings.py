import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui import Client, ui
from nicegui.testing import user_simulation

from wapopt_gui import app, texts
from wapopt_gui.experiment_screen import default_draft, editor_from_draft
from wapopt_gui.services.job_runner import JobState, get_job_runner
from wapopt_gui.services import backend_api
from wapopt_gui.settings import (
    FrontendSettings, Settings, load_frontend_settings, save_frontend_settings,
    selected_workspace, validate_workspace,
)
from wapopt_gui.state.presets import network_preset
from wapopt_gui.wizard import _write_instance


def element(user, label):
    return next(e for e in user.client.elements.values()
                if isinstance(e, ui.input) and e.props.get("label") == label)


def set_input(user, label, value):
    with user.client:
        element(user, label).value = value


async def until(predicate):
    for _ in range(150):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Timeout")


def test_persistence_validation_and_defaults(tmp_path):
    settings = FrontendSettings(True, 7, 2.5)
    save_frontend_settings(tmp_path, settings)
    assert load_frontend_settings(tmp_path) == settings
    draft = default_draft(settings.repetitions, settings.time_limit_s)
    editor = editor_from_draft(draft)
    assert editor.seed_count == 7
    assert editor.time_limit_s == 2.5
    config = editor.to_dict(network_preset("micro").to_dict(), source_dir=tmp_path)
    assert config["seeds"]["count"] == 7
    assert config["time_limit_s"] == 2.5
    save_frontend_settings(tmp_path, FrontendSettings(False, 1, None))
    assert load_frontend_settings(tmp_path) == FrontendSettings(False, 1, None)


def test_unrelated_or_corrupt_file_is_not_overwritten(tmp_path):
    path = tmp_path / "frontend_settings.json"
    for data in ('{"other": 1}', '{"format": "broken"', '{"dark_mode": false}'):
        path.write_text(data, encoding="utf-8")
        with pytest.raises(ValueError, match="Nie można odczytać"):
            load_frontend_settings(tmp_path)
        with pytest.raises(ValueError):
            save_frontend_settings(tmp_path, FrontendSettings())
        assert path.read_text(encoding="utf-8") == data


def test_workspace_validation_and_permissions(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="bezwzględną"):
        validate_workspace(Path("relative"))
    with pytest.raises(ValueError, match="bezwzględną"):
        validate_workspace(tmp_path / ".." / "other")
    with pytest.raises(ValueError, match="istniejącym"):
        validate_workspace(tmp_path / "missing")
    (tmp_path / "results").touch()
    with pytest.raises(ValueError, match="musi być katalogiem"):
        validate_workspace(tmp_path)
    (tmp_path / "results").unlink()
    original = Path.open

    def denied(path, *args, **kwargs):
        if path.name.startswith(".wapopt-write-test"):
            raise PermissionError("odmowa")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    with pytest.raises(ValueError, match="odmowa"):
        validate_workspace(tmp_path)


def test_workspace_symlink_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr("wapopt_gui.settings.ResultsRepository._is_link",
                        lambda path: path == tmp_path)
    with pytest.raises(ValueError, match="Dowiązania"):
        validate_workspace(tmp_path)


def test_startup_reports_storage_permission_error(tmp_path, monkeypatch):
    import sys

    original = Path.open

    def denied(path, *args, **kwargs):
        if path.name.startswith(".wapopt-write-test") and path.parent.name == "gui_storage":
            raise PermissionError("odmowa")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    monkeypatch.setattr(sys, "argv", ["wapopt-gui", "--workspace", str(tmp_path)])
    with pytest.raises(SystemExit, match="odmowa"):
        app.main()


def test_remembered_workspace_and_cli_override(tmp_path, monkeypatch):
    first, second, third = (tmp_path / name for name in ("first", "second", "third"))
    for path in (first, second, third):
        path.mkdir()
    save_frontend_settings(first, FrontendSettings(), selected=second)
    save_frontend_settings(second, FrontendSettings(), selected=third)
    save_frontend_settings(third, FrontendSettings(True, 9, 3))
    monkeypatch.setattr(app, "DEFAULT_WORKSPACE", first)
    assert app.parse_settings([]).workspace == third
    assert app.parse_settings(["--workspace", str(first)]).workspace == first
    assert load_frontend_settings(app.parse_settings([]).workspace).repetitions == 9
    save_frontend_settings(third, FrontendSettings(), selected=first)
    with pytest.raises(ValueError, match="cykl"):
        selected_workspace(first)


def test_ui_errors_and_theme_persistence(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.PAGES[6]).click()
            set_input(user, texts.SETTINGS["repetitions"], "101")
            user.find(texts.SETTINGS["apply"]).click()
            await until(lambda: any(texts.UI["repetitions_invalid"] in m
                                    for m in user.notify.messages))
            assert not (tmp_path / "frontend_settings.json").exists()
            with user.client:
                switch = next(e for e in user.client.elements.values()
                              if isinstance(e, ui.switch) and e.text == texts.UI["dark"])
                switch.value = True
            await until(lambda: (tmp_path / "frontend_settings.json").exists())
            assert load_frontend_settings(tmp_path).dark_mode
            await user.open("/")
            switches = [e for e in user.client.elements.values()
                        if isinstance(e, ui.switch) and e.text == texts.UI["dark"]]
            assert len(switches) == 2 and all(e.value for e in switches)
            assert element(user, texts.SETTINGS["repetitions"]).value == "101"

    asyncio.run(scenario())


def test_ui_persists_defaults_and_preserves_edited_form(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.PAGES[3]).click()
            set_input(user, texts.UI["repetitions"], "3")
            user.find(texts.PAGES[6]).click()
            set_input(user, texts.SETTINGS["repetitions"], "7")
            set_input(user, texts.SETTINGS["limit"], "2,5")
            user.find(texts.SETTINGS["apply"]).click()
            await until(lambda: (tmp_path / "frontend_settings.json").exists())
            assert load_frontend_settings(tmp_path).repetitions == 7
            await user.open("/")
            user.find(texts.PAGES[3]).click()
            assert element(user, texts.UI["repetitions"]).value == "3"
            user.find(texts.UI["reset"]).click()
            await until(lambda: element(user, texts.UI["repetitions"]).value == "7")
            assert element(user, texts.UI["repetitions"]).value == "7"
            assert element(user, texts.UI["limit"]).value == "2.5"

    asyncio.run(scenario())


def test_ui_workspace_change_and_active_job(tmp_path, monkeypatch):
    async def scenario():
        old, new = tmp_path / "old", tmp_path / "new"
        old.mkdir()
        new.mkdir()
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(old, 8090), raising=False)
        monkeypatch.setattr(app.Storage, "path", old / "storage")
        monkeypatch.setattr(app.tempfile, "tempdir", app.tempfile.tempdir)
        runner = get_job_runner(old)
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.PAGES[6]).click()
            set_input(user, texts.SETTINGS["workspace"], str(new))
            runner._states["solve"] = JobState(status="running")
            user.find(texts.SETTINGS["apply"]).click()
            await until(lambda: any(texts.SETTINGS["active"] in m for m in user.notify.messages))
            assert app.nicegui_app.state.settings.workspace == old
            assert not (new / "frontend_settings.json").exists()
            runner._states["solve"] = JobState()
            runner._states["experiment"] = JobState(status="starting")
            user.find(texts.SETTINGS["apply"]).click()
            await until(lambda: sum(texts.SETTINGS["active"] in m
                                    for m in user.notify.messages) >= 2)
            assert app.nicegui_app.state.settings.workspace == old
            runner._states["experiment"] = JobState()
            for _ in range(30):
                user.find(texts.SETTINGS["apply"]).click()
                await asyncio.sleep(0.1)
                if app.nicegui_app.state.settings.workspace == new:
                    break
            assert app.nicegui_app.state.settings.workspace == new, user.notify.messages
            assert load_frontend_settings(new).repetitions == 20
            assert app.Storage.path == new / "data" / "gui_storage"
            await user.open("/")
            assert element(user, texts.SETTINGS["workspace"]).value == str(new)
            user.find(texts.PAGES[3]).click()
            await user.should_see(str(new / "results"))
            user.find(texts.UI["save"]).click()
            await until(lambda: bool(list((new / "data" / "settings").glob("*.json"))))
            assert not (old / "data" / "settings").exists()
            assert json.loads((new / "frontend_settings.json").read_text(
                encoding="utf-8"))["workspace"] == str(new)

    asyncio.run(scenario())


def test_real_running_solve_blocks_workspace_change(tmp_path, monkeypatch):
    async def scenario():
        old, new = tmp_path / "old", tmp_path / "new"
        old.mkdir()
        new.mkdir()
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(old), raising=False)
        monkeypatch.setattr(app.Storage, "path", old / "storage")
        config = network_preset("micro").to_dict()
        config["users"]["count"] = {"mode": "fixed", "n": 10}
        config["users"]["demand_mbps"] = {"mode": "constant", "value": 5}
        config["candidates"] = {
            "placement": {"mode": "grid", "rows": 4, "cols": 8},
            "radius_m": 1000, "capacity_mbps": 5, "cost": 1,
        }
        instance = backend_api.generate(config)
        path = _write_instance(old, "gui_jobs", instance)
        runner = get_job_runner(old)
        await runner.start_solve(path, "exact")
        try:
            async with user_simulation(app.index) as user:
                await user.open("/")
                user.find(texts.PAGES[6]).click()
                set_input(user, texts.SETTINGS["workspace"], str(new))
                user.find(texts.SETTINGS["apply"]).click()
                await until(lambda: any(texts.SETTINGS["active"] in m
                                        for m in user.notify.messages))
                assert app.nicegui_app.state.settings.workspace == old
                assert runner.snapshot("solve").status == "running"
                assert not (new / "frontend_settings.json").exists()
        finally:
            await runner.stop("solve")

    asyncio.run(scenario())


def test_workspace_change_requires_other_tabs_closed(tmp_path, monkeypatch):
    async def scenario():
        old, new = tmp_path / "old", tmp_path / "new"
        old.mkdir()
        new.mkdir()
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(old), raising=False)
        monkeypatch.setattr(app.Storage, "path", old / "storage")
        async with user_simulation(app.index) as first:
            await first.open("/")
            other = SimpleNamespace(is_deleted=False,
                                    _wapopt_wizard=SimpleNamespace(workspace=old))
            monkeypatch.setitem(Client.instances, "other-tab", other)
            first.find(texts.PAGES[6]).click()
            set_input(first, texts.SETTINGS["workspace"], str(new))
            for _ in range(30):
                first.find(texts.SETTINGS["apply"]).click()
                await asyncio.sleep(0.1)
                if any(texts.SETTINGS["other_tabs"] in m for m in first.notify.messages):
                    break
            assert any(texts.SETTINGS["other_tabs"] in m for m in first.notify.messages)
            assert app.nicegui_app.state.settings.workspace == old
            assert not (new / "frontend_settings.json").exists()
            monkeypatch.delitem(Client.instances, "other-tab")

    asyncio.run(scenario())
