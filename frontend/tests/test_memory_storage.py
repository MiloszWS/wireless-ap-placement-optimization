import asyncio
from nicegui import ui
from nicegui.testing import user_simulation

from wapopt_gui import app, texts
from wapopt_gui.settings import Settings
from wapopt_gui.wizard import Wizard


def input_for(user, label):
    return next(e for e in user.client.elements.values()
                if isinstance(e, ui.input) and e.props.get("label") == label)


def test_memory_storage_survives_new_clients():
    async def scenario():
        async with user_simulation(app.index) as user:
            await user.open("/")
            with user.client:
                input_for(user, texts.UI["width"]).value = "177"
            user.find(texts.PAGES[3]).click()
            with user.client:
                input_for(user, texts.UI["exp_name"]).value = "memory-draft"
                input_for(user, texts.UI["repetitions"]).value = "invalid"
            await user.open("/")
            assert input_for(user, texts.UI["exp_name"]).value == "memory-draft"
            assert input_for(user, texts.UI["repetitions"]).value == "invalid"
            assert user.client._wapopt_wizard.storage["selected_page"] == texts.PAGES[3]
        async with user_simulation(app.index) as user:
            await user.open("/")
            assert input_for(user, texts.UI["exp_name"]).value == "memory-draft"
            user.find(texts.PAGES[0]).click()
            assert float(input_for(user, texts.UI["width"]).value) == 177

    asyncio.run(scenario())


def test_workspace_state_is_shared_per_workspace_but_not_aliased(tmp_path):
    first = Wizard(tmp_path / "first")
    second = Wizard(tmp_path / "second")
    first.storage["experiment_draft"] = {"name": "first"}
    second.storage["experiment_draft"] = {"name": "second"}
    assert Wizard(tmp_path / "first").storage["experiment_draft"]["name"] == "first"
    assert Wizard(tmp_path / "second").storage["experiment_draft"]["name"] == "second"
    assert first.storage is not second.storage


def test_workspace_switch_copies_current_form_and_preserves_old_state(tmp_path, monkeypatch):
    async def scenario():
        old, new = tmp_path / "old", tmp_path / "new"
        old.mkdir()
        new.mkdir()
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(old))
        async with user_simulation(app.index) as user:
            await user.open("/")
            with user.client:
                input_for(user, texts.UI["width"]).value = "177"
            user.find(texts.PAGES[3]).click()
            with user.client:
                input_for(user, texts.UI["exp_name"]).value = "switch-draft"
            wizard = user.client._wapopt_wizard
            old_storage = wizard.storage
            old_storage["selected_results"] = str(old / "results")
            user.find(texts.PAGES[6]).click()
            with user.client:
                input_for(user, texts.SETTINGS["workspace"]).value = str(new)
            user.find(texts.SETTINGS["apply"]).click()
            for _ in range(200):
                if app.nicegui_app.state.settings.workspace == new:
                    break
                await asyncio.sleep(0.05)
            assert app.nicegui_app.state.settings.workspace == new
            assert wizard.storage is not old_storage
            assert old_storage["selected_results"] == str(old / "results")
            assert "selected_results" not in wizard.storage
            assert wizard.storage["experiment_draft"]["name"] == "switch-draft"
            await user.open("/")
            user.find(texts.PAGES[0]).click()
            assert float(input_for(user, texts.UI["width"]).value) == 177
            user.find(texts.PAGES[3]).click()
            assert input_for(user, texts.UI["exp_name"]).value == "switch-draft"
            with user.client:
                input_for(user, texts.UI["exp_name"]).value = "new-only"
            assert old_storage["experiment_draft"]["name"] == "switch-draft"

    asyncio.run(scenario())
