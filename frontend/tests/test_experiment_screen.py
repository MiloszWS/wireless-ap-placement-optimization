import asyncio
import copy
import json
import time
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.elements.upload_files import SmallFileUpload
from nicegui.testing import user_simulation

from wapopt_gui import app, experiment_screen, texts
from wapopt_gui.experiment_screen import draft_from_config, editor_from_draft
from wapopt_gui.services.job_runner import JobState, get_job_runner
from wapopt_gui.settings import Settings
from wapopt_gui.state.presets import network_preset

T = texts.UI


class FakeRunner:
    def __init__(self, path):
        self.path = path
        self.state = JobState()
        self.config = None
        self.resumed = None
        self.stops = 0

    def snapshot(self):
        return copy.deepcopy(self.state)

    async def start(self, config):
        self.config = config
        self.state = JobState(status="running", directory=self.path, started_at="start",
                              total_runs=8, completed_runs=1,
                              current={"instance_id": "instancja", "algorithm": "exact"},
                              counts={"feasible": 1}, runtimes=[1.0], log=["pierwszy", "drugi"])
        return self.snapshot()

    async def stop(self):
        self.stops += 1
        self.state.status = "cancelled"
        return self.snapshot()

    async def resume(self, directory):
        self.resumed = directory
        self.state.status = "running"
        return self.snapshot()

    async def uncertain_running(self):
        return []


def element(user, cls, label):
    return next(e for e in user.client.elements.values()
                if isinstance(e, cls) and e.props.get("label") == label)


def set_input(user, label, value):
    with user.client:
        element(user, ui.input, label).value = value


async def until(predicate):
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Timeout")


def test_experiment_controls_start_and_reload(tmp_path, monkeypatch):
    async def scenario():
        runner = FakeRunner(tmp_path / "results" / "badanie" / "data")
        monkeypatch.setattr(experiment_screen, "get_job_runner", lambda _: runner)
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.PAGES[3]).click()
            await user.should_see(T["sweep_parameter"])
            with user.client:
                element(user, ui.select, T["sweep_parameter"]).value = "density"
            await user.should_see(T["generate_range"])
            set_input(user, T["exp_name"], "badanie")
            set_input(user, T["range_start"], "0,1")
            set_input(user, T["range_end"], "0,2")
            set_input(user, T["range_step"], "0,1")
            user.find(T["generate_range"]).click()
            await user.should_see("0.2")
            set_input(user, T["seed_start"], "12")
            set_input(user, T["repetitions"], "2")
            with user.client:
                checkbox = next(e for e in user.client.elements.values()
                                if isinstance(e, ui.checkbox) and e.text == T["clustered"])
                checkbox.value = True
                checkbox = next(e for e in user.client.elements.values()
                                if isinstance(e, ui.checkbox) and e.text == "hybrid")
                checkbox.value = True
            await until(lambda: sum(isinstance(e, ui.input)
                                    and e.props.get("label") == T["max_pair_moves"]
                                    for e in user.client.elements.values()) == 2)
            controls = [e for e in user.client.elements.values()
                        if isinstance(e, ui.input) and e.props.get("label") == T["max_pair_moves"]]
            with user.client:
                controls[-1].value = "7"
                switch = next(e for e in user.client.elements.values()
                              if isinstance(e, ui.switch) and e.text == T["limit_enabled"])
                switch.value = True
            await user.should_see(T["limit"])
            set_input(user, T["limit"], "2,5")
            await user.open("/")
            user.find(texts.PAGES[3]).click()
            assert element(user, ui.input, T["exp_name"]).value == "badanie"
            assert element(user, ui.input, T["limit"]).value == "2,5"
            user.find(T["start_experiment"]).click()
            await until(lambda: runner.config is not None)
            config = runner.config
            assert config["seeds"] == {"start": 12, "count": 2}
            assert config["sweep"] == {
                "users.count": [{"mode": "density", "density_per_100m2": 0.1},
                                {"mode": "density", "density_per_100m2": 0.2}],
                "users.distribution.mode": ["uniform", "clustered"],
            }
            assert config["algorithms"] == [
                {"name": "greedy"}, {"name": "hybrid", "params": {"max_pair_moves": 7}}]
            assert config["time_limit_s"] == 2.5
            await user.should_see("Bieżący przebieg: instancja")
            await user.should_see(texts.RESULTS_PARTIAL)
            tabs = next(e for e in user.client.elements.values() if isinstance(e, ui.tabs))
            assert tabs.value == texts.PAGES[4]
            await user.open("/")
            await user.should_see("Bieżący przebieg: instancja")

    asyncio.run(scenario())


def test_stop_confirmation_resume_and_results(tmp_path, monkeypatch):
    async def scenario():
        directory = tmp_path / "results" / "badanie" / "data"
        runner = FakeRunner(directory)
        runner.state = JobState(status="running", directory=directory, started_at="start")
        monkeypatch.setattr(experiment_screen, "get_job_runner", lambda _: runner)
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.PAGES[4]).click()
            await until(lambda: any(isinstance(e, ui.button)
                                    and e.props.get("label") == T["stop"]
                                    and not e.props.get("disable")
                                    for e in user.client.elements.values()))
            user.find(T["stop"]).click()
            await user.should_see(T["confirm_stop"])
            await asyncio.sleep(1.1)
            user.find(T["cancel"]).click()
            assert runner.stops == 0
            user.find(T["stop"]).click()
            user.find(T["confirm"]).click()
            await until(lambda: runner.stops == 1)
            await user.should_see("Stan: przerwano", retries=100)
            with user.client:
                # The selected folder may come from an earlier page refresh.
                selector = element(user, ui.select, T["resume_folder"])
                selector.options[str(directory)] = str(directory)
                selector.update()
                selector.value = str(directory)
            user.find(T["resume"]).click()
            await until(lambda: runner.resumed is not None)
            assert runner.resumed == directory
            user.find(T["show_results"]).click()
            await user.should_see(T["selected_results"].format(path=directory))

    asyncio.run(scenario())


def test_hidden_progress_defers_render_but_keeps_polling(tmp_path, monkeypatch):
    async def scenario():
        runner = FakeRunner(tmp_path)
        runner.state = JobState(status="running", runtimes=[1.0], completed_runs=1)
        monkeypatch.setattr(experiment_screen, "get_job_runner", lambda _: runner)
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.PAGES[4]).click()
            screen = user.client._wapopt_wizard.experiment_screen
            await until(lambda: screen.state.completed_runs == 1)
            user.find(texts.PAGES[0]).click()
            plot = next(e for e in user.client.elements.values() if isinstance(e, ui.plotly))
            runner.state.completed_runs = 2
            runner.state.runtimes = [1.0, 2.0]
            await until(lambda: screen.state.completed_runs == 2)
            assert not plot.is_deleted
            assert plot.figure["data"][0]["y"] == [1.0]
            user.find(texts.PAGES[4]).click()
            await until(lambda: plot.is_deleted)
            latest = next(e for e in user.client.elements.values() if isinstance(e, ui.plotly))
            assert latest.figure["data"][0]["y"] == [1.0, 2.0]

    asyncio.run(scenario())


def test_editor_rejects_bad_draft_and_unsupported_import(tmp_path):
    draft = experiment_screen.default_draft()
    draft["algorithms"] = {}
    with pytest.raises(ValueError, match=T["algorithms_required"]):
        editor_from_draft(draft).to_dict(network_preset("micro").to_dict(), source_dir=tmp_path)
    draft["algorithms"] = {"greedy": {}}
    draft["seed_count"] = "101"
    with pytest.raises(ValueError, match=T["repetitions_invalid"]):
        editor_from_draft(draft).to_dict(network_preset("micro").to_dict(), source_dir=tmp_path)
    config = {
        "name": "test", "base_scenario": network_preset("micro").to_dict(),
        "seeds": {"start": 0, "count": 1}, "algorithms": [{"name": "greedy"}],
        "sweep": {"area.width_m": [20, 30]},
    }
    with pytest.raises(ValueError, match=T["unsupported_editor"]):
        draft_from_config(config)


def test_area_chips_warning_and_no_algorithm(tmp_path, monkeypatch):
    async def scenario():
        runner = FakeRunner(tmp_path)
        monkeypatch.setattr(experiment_screen, "get_job_runner", lambda _: runner)
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.PAGES[3]).click()
            with user.client:
                element(user, ui.select, T["sweep_parameter"]).value = "area"
            await user.should_see(T["range_area"])
            # Use the editor's preset button, not the network preset button.
            buttons = [e for e in user.client.elements.values()
                       if isinstance(e, ui.button) and e.props.get("label") == T["micro"]]
            choice = user.find(T["micro"])
            choice.elements = {buttons[-1]}
            choice.click()
            await user.should_see("45x30")
            set_input(user, T["sweep_value"], "70x40")
            user.find(T["add_value"]).click()
            await user.should_see("70x40")
            chip = next(e for e in user.client.elements.values()
                        if isinstance(e, ui.chip) and e.text == "45x30")
            with user.client:
                chip.value = False
            await until(lambda: not any(isinstance(e, ui.chip) and e.text == "45x30"
                                        for e in user.client.elements.values()))
            with user.client:
                checkbox = next(e for e in user.client.elements.values()
                                if isinstance(e, ui.checkbox) and e.text == "exact")
                checkbox.value = True
            await user.should_see("Algorytm dokładny dla m", retries=100)
            with user.client:
                for e in list(user.client.elements.values()):
                    if isinstance(e, ui.checkbox) and e.text in {"exact", "greedy"}:
                        e.value = False
            user.find(T["start_experiment"]).click()
            await until(lambda: any(T["algorithms_required"] in m for m in user.notify.messages))
            assert runner.config is None

    asyncio.run(scenario())


def test_snapshot_timeout_does_not_spawn_duplicate_reads(tmp_path, monkeypatch):
    class SlowRunner(FakeRunner):
        def __init__(self, path):
            super().__init__(path)
            self.reads = 0

        def snapshot(self):
            self.reads += 1
            time.sleep(0.7)
            return super().snapshot()

    async def scenario():
        runner = SlowRunner(Path(tmp_path))
        monkeypatch.setattr(experiment_screen, "get_job_runner", lambda _: runner)
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            await asyncio.sleep(0.65)
            assert runner.reads == 1
            await user.should_see(texts.PAGES[0])
            await asyncio.sleep(0.5)

    asyncio.run(scenario())


def test_real_runner_from_ui(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            config = network_preset("micro").to_dict()
            config["users"]["count"] = {"mode": "fixed", "n": 2}
            config["candidates"]["placement"] = {"mode": "grid", "rows": 1, "cols": 1}
            config["candidates"]["radius_m"] = 100
            upload = element(user, ui.upload, T["load"])
            await upload.handle_uploads([SmallFileUpload(
                "scenariusz.json", "application/json", json.dumps(config).encode())])
            await user.should_see("Kandydaci AP: 1", retries=100)
            user.find(texts.PAGES[3]).click()
            set_input(user, T["exp_name"], "test_rzeczywisty")
            set_input(user, T["repetitions"], "1")
            await until(lambda: any(isinstance(e, ui.slider) and e.value == 1
                                    and e.props.get("max") == 100
                                    for e in user.client.elements.values()))
            assert user.client._wapopt_wizard.storage["experiment_draft"]["seed_count"] == "1"
            user.find(T["start_experiment"]).click()
            runner = get_job_runner(tmp_path)
            await until(lambda: runner.snapshot().status != "idle")
            state = await asyncio.wait_for(runner.wait(), timeout=30)
            assert state.status == "finished", state.error
            assert state.completed_runs == state.total_runs == 1
            saved = json.loads((state.directory / "experiment.json").read_text(encoding="utf-8"))
            assert saved["name"] == "test_rzeczywisty"
            assert saved["seeds"]["count"] == 1
            await user.should_see("Stan: zakończono", retries=100)

    asyncio.run(scenario())
