import asyncio
import csv
import json

import plotly.graph_objects as go
from nicegui import ui
from nicegui.elements.upload_files import SmallFileUpload
from nicegui.testing import user_simulation

from wapopt_gui import app, texts
from wapopt_gui.results_screen import ResultsScreen
from wapopt_gui.services import backend_api
from wapopt_gui.services.job_runner import get_job_runner
from wapopt_gui.settings import Settings
from wapopt_gui.state.presets import network_preset


async def until(predicate, timeout=30):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.05)

    await asyncio.wait_for(poll(), timeout)


def control(user, kind, label):
    return next(e for e in user.client.elements.values()
                if isinstance(e, kind) and e.props.get("label") == label)


def set_input(user, label, value):
    with user.client:
        control(user, ui.input, label).value = value


def select_algorithm(user, name):
    checkbox = next(e for e in user.client.elements.values()
                    if isinstance(e, ui.checkbox) and e.text == name)
    if not checkbox.value:
        with user.client:
            checkbox.value = True


def test_micro_all_registry_algorithms_from_gui_to_results(tmp_path, monkeypatch):
    async def scenario():
        captured = []

        class Capture(ResultsScreen):
            def __init__(self, wizard):
                super().__init__(wizard)
                captured.append(self)

        monkeypatch.setattr(app, "ResultsScreen", Capture)
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.UI["micro"]).click()
            await user.should_see("Użytkownicy: 16")
            user.find(texts.PAGES[3]).click()
            set_input(user, texts.UI["exp_name"], "e2e_micro")
            set_input(user, texts.UI["repetitions"], "2")
            names = backend_api.algorithm_names()
            assert names
            for name in names:
                select_algorithm(user, name)
                await until(lambda: name in user.client._wapopt_wizard.experiment_screen.draft[
                    "algorithms"])
                await asyncio.sleep(0.05)
            with user.client:
                switch = next(e for e in user.client.elements.values()
                              if isinstance(e, ui.switch)
                              and e.text == texts.UI["limit_enabled"])
                switch.value = True
            await until(lambda: user.client._wapopt_wizard.experiment_screen.draft[
                "limit_enabled"])
            await user.should_see(texts.UI["limit"])
            set_input(user, texts.UI["limit"], "3")
            await until(lambda: user.client._wapopt_wizard.experiment_screen.draft["limit"] == "3")
            user.find(texts.UI["start_experiment"]).click()
            runner = get_job_runner(tmp_path)
            await until(lambda: runner.snapshot().pid is not None)
            pid = runner.snapshot().pid
            assert pid > 0
            await until(lambda: any(e["event"] == "run_started"
                                    for e in runner.snapshot().events))
            await user.should_see("Stan: trwa", retries=100)
            await user.open("/")
            await user.should_see("Stan:", retries=100)
            state = await asyncio.wait_for(runner.wait(), 90)
            assert state.status == "finished", state.error
            assert state.returncode == 0
            assert state.completed_runs == state.total_runs == 2 * len(names)
            events = state.events
            assert events[0]["event"] == "started"
            assert events[-1]["event"] == "finished"
            assert sum(e["event"] == "instance_generated" for e in events) == 2
            assert sum(e["event"] == "run_started" for e in events) == 2 * len(names)
            assert sum(e["event"] == "run_finished" for e in events) == 2 * len(names)
            directory = state.directory
            saved = json.loads((directory / "experiment.json").read_text(encoding="utf-8"))
            assert saved["seeds"]["count"] == 2
            assert saved["base_scenario"]["area"] == {"width_m": 45, "height_m": 30}
            assert {a["name"] for a in saved["algorithms"]} == set(names)
            assert saved["time_limit_s"] == 3
            assert json.loads((directory / "status.json").read_text(
                encoding="utf-8"))["status"] == "finished"
            with (directory / "summary.csv").open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            assert len(rows) == len({row["run_id"] for row in rows}) == 2 * len(names)
            assert {row["algorithm"] for row in rows} == set(names)
            assert len(list((directory / "instances").glob("*.json"))) == 2
            assert len(list((directory / "runs").glob("*.json"))) == 2 * len(names)
            assert (directory / "environment.json").is_file()
            await user.should_see("Stan: zakończono", retries=100)
            user.find(texts.UI["show_results"]).click()
            await until(lambda: captured and captured[-1].result is not None)
            screen = captured[-1]
            assert screen.result.path == directory
            await user.should_see(texts.RESULTS["cards"])
            await user.should_see(texts.RESULTS["failure"])
            grid = next(e for e in user.client.elements.values() if isinstance(e, ui.aggrid))
            assert len(grid.options["rowData"]) == len(rows)
            assert all(c["filter"] and c["sortable"] for c in grid.options["columnDefs"])
            listener = next(item for item in grid._event_listeners.values()
                            if item.type == "cellClicked")
            with user.client:
                grid._handle_event({"listener_id": listener.id, "args": {"_row_index": 0}})
            await user.should_see(texts.RESULTS["comparison"])
            # The progress timer can insert its dict-backed plot after the maps.
            plots = [e for e in user.client.elements.values()
                     if isinstance(e, ui.plotly) and isinstance(e.figure, go.Figure)]
            maps = plots[-len(names):]
            assert len(maps) == len(names)
            for plot in maps:
                assert list(plot.figure.layout.xaxis.range) == [0, 45]
                assert list(plot.figure.layout.yaxis.range) == [0, 30]
                assert sum(len(trace.x) for trace in plot.figure.data
                           if trace.mode == "markers") >= 16
            print(f"E2E workspace={tmp_path} pid={pid} results={directory}")
            print(f"E2E algorithms={names} events={[e['event'] for e in events]}")
            print(f"E2E rows={len(rows)} maps={len(maps)} plotly={len(plots)}")

    asyncio.run(scenario())


def test_invalid_input_blocks_start_and_large_exact_can_start(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            set_input(user, texts.UI["width"], "invalid")
            await until(lambda: "area.width_m" in user.client._wapopt_wizard.drafts)
            await until(lambda: any(texts.UI["invalid_number"] in message
                                    for message in user.notify.messages))
            notifications_before_start = len(user.notify.messages)
            user.find(texts.PAGES[3]).click()
            user.find(texts.UI["start_experiment"]).click()
            await until(lambda: len(user.notify.messages) > notifications_before_start)
            assert texts.UI["invalid_number"] in user.notify.messages[-1]
            runner = get_job_runner(tmp_path)
            assert runner.snapshot().status == "idle"
            assert not (tmp_path / "results").exists()
            user.find(texts.PAGES[0]).click()
            user.find(texts.UI["large"]).click()
            user.find(texts.PAGES[3]).click()
            set_input(user, texts.UI["exp_name"], "large_exact")
            set_input(user, texts.UI["repetitions"], "1")
            select_algorithm(user, "exact")
            await until(lambda: "exact" in user.client._wapopt_wizard.experiment_screen.draft[
                "algorithms"])
            await asyncio.sleep(0.05)
            with user.client:
                switch = next(e for e in user.client.elements.values()
                              if isinstance(e, ui.switch)
                              and e.text == texts.UI["limit_enabled"])
                switch.value = True
            await until(lambda: user.client._wapopt_wizard.experiment_screen.draft[
                "limit_enabled"])
            await user.should_see(texts.UI["limit"])
            set_input(user, texts.UI["limit"], "0.1")
            await until(lambda: user.client._wapopt_wizard.experiment_screen.draft["limit"] == "0.1")
            try:
                user.find(texts.UI["start_experiment"]).click()
                await until(lambda: runner.snapshot().pid is not None)
                state = await asyncio.wait_for(runner.wait(), 90)
                assert state.status == "finished", state.error
                saved = json.loads((state.directory / "experiment.json").read_text(
                    encoding="utf-8"))
                assert saved["time_limit_s"] == 0.1
                assert any(e.get("algorithm") == "exact" and e["event"] == "run_started"
                           for e in state.events)
                print(f"LARGE results={state.directory} events={len(state.events)}")
            finally:
                if runner.snapshot().status in {"starting", "running"}:
                    await runner.stop()

    asyncio.run(scenario())


def test_real_gui_stop_partial_results_reload_and_resume(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            config = network_preset("micro").to_dict()
            config["users"]["count"] = {"mode": "fixed", "n": 10}
            config["users"]["demand_mbps"] = {"mode": "constant", "value": 5}
            config["candidates"] = {
                "placement": {"mode": "grid", "rows": 4, "cols": 8},
                "radius_m": 1000, "capacity_mbps": 5, "cost": 1,
            }
            upload = control(user, ui.upload, texts.UI["load"])
            await upload.handle_uploads([SmallFileUpload(
                "scenario.json", "application/json", json.dumps(config).encode())])
            await user.should_see("Kandydaci AP: 32", retries=100)
            user.find(texts.PAGES[3]).click()
            set_input(user, texts.UI["exp_name"], "stop_resume")
            set_input(user, texts.UI["repetitions"], "1")
            select_algorithm(user, "exact")
            await until(lambda: "exact" in user.client._wapopt_wizard.experiment_screen.draft[
                "algorithms"])
            with user.client:
                switch = next(e for e in user.client.elements.values()
                              if isinstance(e, ui.switch)
                              and e.text == texts.UI["limit_enabled"])
                switch.value = True
            await until(lambda: user.client._wapopt_wizard.experiment_screen.draft[
                "limit_enabled"])
            await user.should_see(texts.UI["limit"])
            set_input(user, texts.UI["limit"], "30")
            await until(lambda: user.client._wapopt_wizard.experiment_screen.draft["limit"] == "30")
            runner = get_job_runner(tmp_path)
            try:
                user.find(texts.UI["start_experiment"]).click()
                await until(lambda: runner.snapshot().current is not None
                            and runner.snapshot().current["algorithm"] == "exact")
                assert runner.snapshot().completed_runs == 1
                await user.should_see("Bieżący przebieg:", retries=100)
                await user.open("/")
                await user.should_see("Bieżący przebieg:", retries=100)
                user.find(texts.UI["show_results"]).click()
                await user.should_see(texts.RESULTS_PARTIAL, retries=100)
                await user.should_see(texts.RESULTS["table"], retries=100)
                grid = next(e for e in user.client.elements.values() if isinstance(e, ui.aggrid))
                assert len(grid.options["rowData"]) == 1
                user.find(texts.PAGES[4]).click()
                await until(lambda: not control(user, ui.button, texts.UI["stop"]).props.get(
                    "disable"))
                user.find(texts.UI["stop"]).click()
                dialog = next(d for d in user.client.elements.values()
                              if isinstance(d, ui.dialog)
                              and any(isinstance(e, ui.label)
                                      and e.text == texts.UI["confirm_stop"]
                                      for e in d.descendants()))
                confirm = next(e for e in dialog.descendants() if isinstance(e, ui.button)
                               and e.props.get("label") == texts.UI["confirm"])
                selected = user.find(texts.UI["confirm"])
                selected.elements = {confirm}
                selected.click()
                await until(lambda: runner.snapshot().status in {"cancelled", "finished", "failed"})
                stopped = runner.snapshot()
                assert stopped.status == "cancelled", (stopped.status, stopped.error, stopped.log)
                assert json.loads((stopped.directory / "status.json").read_text(
                    encoding="utf-8"))["status"] == "cancelled"
                with (stopped.directory / "summary.csv").open(
                        encoding="utf-8", newline="") as stream:
                    assert len(list(csv.DictReader(stream))) == 1
                await user.open("/")
                user.find(texts.UI["refresh_folders"]).click()
                await until(lambda: str(stopped.directory) in control(
                    user, ui.select, texts.UI["resume_folder"]).options)
                with user.client:
                    control(user, ui.select, texts.UI["resume_folder"]).value = str(
                        stopped.directory)
                await until(lambda: user.client._wapopt_wizard.storage.get("resume_folder")
                            == str(stopped.directory))
                user.find(texts.UI["resume"]).click()
                await until(lambda: runner.snapshot().status == "running")
                state = await asyncio.wait_for(runner.wait(), 60)
                assert state.status == "finished", state.error
                assert state.directory == stopped.directory
                with (state.directory / "summary.csv").open(
                        encoding="utf-8", newline="") as stream:
                    rows = list(csv.DictReader(stream))
                assert len(rows) == len({row["run_id"] for row in rows}) == 2
                assert any(e.get("skipped") for e in state.events if e["event"] == "run_finished")
                print(f"RESUME results={state.directory} unique_rows={len(rows)}")
            finally:
                if runner.snapshot().status in {"starting", "running"}:
                    await runner.stop()

    asyncio.run(scenario())
