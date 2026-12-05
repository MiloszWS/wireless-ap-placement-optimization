import asyncio
import json
import os
import subprocess

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from wapopt_gui import app, texts
from wapopt_gui.components.charts import analyze_results
from wapopt_gui.results_screen import ResultsScreen, _column_label
from wapopt_gui.services import results_view
from wapopt_gui.services.job_runner import get_job_runner
from wapopt_gui.services.results_repository import ResultsRepository
from wapopt_gui.settings import Settings
from wapopt_gui.state.presets import network_preset


async def until(predicate):
    for _ in range(400):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Timeout")


def config():
    scenario = network_preset("micro").to_dict()
    scenario["users"]["count"] = {"mode": "fixed", "n": 2}
    scenario["candidates"] = {
        "placement": {"mode": "grid", "rows": 1, "cols": 2},
        "radius_m": 1000, "capacity_mbps": 1000, "cost": 1,
    }
    return {"name": "wyniki", "base_scenario": scenario,
            "seeds": {"start": 0, "count": 2},
            "sweep": {"area": [{"width_m": 30, "height_m": 20},
                               {"width_m": 40, "height_m": 30}]},
            "algorithms": [{"name": "exact"}, {"name": "greedy"}]}


async def experiment(workspace):
    runner = get_job_runner(workspace)
    await runner.start(config())
    state = await asyncio.wait_for(runner.wait(), 60)
    assert state.status == "finished", state.error
    return state.directory


def test_real_results_cards_grid_map_and_png(tmp_path, monkeypatch):
    async def scenario():
        directory = await experiment(tmp_path)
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
            user.find(texts.PAGES[4]).click()
            await user.should_see("Stan: zakończono", retries=100)
            user.find(texts.UI["show_results"]).click()
            await until(lambda: captured and len(captured[0].history) == 1)
            await user.should_see(texts.UI["selected_results"].format(path=directory))
            await user.should_see(texts.RESULTS["cards"])
            await user.should_see(texts.RESULTS["failure"])
            screen = captured[0]
            assert len(screen.groups) == 1
            assert len(screen.result.rows) == 8
            assert len(analyze_results(screen.filtered_rows(), screen.algorithms).common_keys) == 4
            grid = next(e for e in user.client.elements.values() if isinstance(e, ui.aggrid))
            assert len(grid.options["rowData"]) == 8
            assert all(c["filter"] and c["sortable"] for c in grid.options["columnDefs"])
            assert all(c["headerName"] == _column_label(c["field"])
                       for c in grid.options["columnDefs"])
            assert grid.options["localeText"] == texts.AG_GRID_PL
            assert grid.options["suppressFieldDotNotation"] is True
            assert "autoSizeStrategy" not in grid.options
            assert grid.options["localeText"]["pageSizeSelectorLabel"] == "Wierszy na stronie:"
            assert _column_label("sweep_area") == "Parametr badany: Rozmiar mapy"
            assert _column_label("sweep_custom") == "Parametr badany: custom"
            assert _column_label("sweep_users.count.n") == "Parametr badany: users.count.n"
            assert _column_label("extra") == "Pole: extra"
            listener = next(item for item in grid._event_listeners.values()
                            if item.type == "cellClicked")
            assert listener.js_handler == "(e) => emit(e.data)"
            with user.client:
                grid._handle_event({"listener_id": listener.id, "args": {"_row_index": 0}})
            await user.should_see(texts.RESULTS["comparison"])
            def solution_maps():
                return [e for e in user.client.elements.values()
                        if isinstance(e, ui.plotly) and hasattr(e.figure, "layout")
                        and e.figure.layout.yaxis.scaleanchor == "x"]

            await until(lambda: len(solution_maps()) == 2)
            maps = solution_maps()
            assert maps[0].figure["layout"]["xaxis"]["range"] == maps[1].figure["layout"]["xaxis"]["range"]
            assert maps[0].figure["layout"]["yaxis"]["range"] == maps[1].figure["layout"]["yaxis"]["range"]
            for plot in maps:
                assert plot.figure.layout.xaxis.constrain == "domain"
                assert plot.figure.layout.yaxis.constrain == "domain"
                assert plot.figure.layout.legend.orientation == "h"
            assert any(trace["name"] == texts.UI["assignment_layer"]
                       for trace in maps[0].figure["data"])
            with user.client:
                screen.set_option("metric", "runtime_s")
                screen.set_option("log_time", True)
                screen.set_filter("sweep_area", "30x20")
            assert len(screen.filtered_rows()) == 4
            await until(lambda: any(
                hasattr(e.figure, "layout") and e.figure.layout.yaxis.type == "log"
                for e in user.client.elements.values() if isinstance(e, ui.plotly)))
            with user.client:
                await screen.generate()
            assert len(list((directory / "plots").rglob("*.png"))) == 5
            assert len(results_view.pngs(screen.repo, directory)) == 5
            await user.should_see(texts.RESULTS["gallery"])

    asyncio.run(scenario())


def test_partial_corrupt_history_search_and_confirmed_delete(tmp_path, monkeypatch):
    async def scenario():
        directory = await experiment(tmp_path)
        status = directory / "status.json"
        data = json.loads(status.read_text(encoding="utf-8"))
        data["status"] = "cancelled"
        status.write_text(json.dumps(data), encoding="utf-8")
        broken = tmp_path / "results" / "uszkodzony" / "stamp"
        broken.mkdir(parents=True)
        (broken / "experiment.json").write_text("{", encoding="utf-8")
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
            user.find(texts.PAGES[5]).click()
            await until(lambda: captured and len(captured[0].history) == 2)
            await user.should_see(texts.RESULTS_PARTIAL)
            await user.should_see(texts.RESULTS_CORRUPT)
            with user.client:
                captured[0].select(next(r for r in captured[0].history if r.path == directory))
            await user.should_see(texts.RESULTS["cards"])
            await user.should_see(texts.RESULTS_PARTIAL)
            search = next(e for e in user.client.elements.values()
                          if isinstance(e, ui.input)
                          and e.props.get("label") == texts.RESULTS["search"])
            with user.client:
                search.value = "uszkodzony"
            await until(lambda: not [e for e in user.client.elements.values()
                                     if isinstance(e, ui.button)
                                     and e.props.get("label") == texts.UI["delete"]])
            assert broken.exists()
            with user.client:
                search.value = "wyniki"
            await until(lambda: len([e for e in user.client.elements.values()
                                     if isinstance(e, ui.button)
                                     and e.props.get("label") == texts.UI["delete"]]) == 1)
            user.find(texts.UI["delete"]).click()
            await user.should_see(texts.RESULTS["delete_confirm"])
            user.find(texts.UI["cancel"]).click()
            assert directory.exists()
            user.find(texts.UI["delete"]).click()
            user.find(texts.UI["confirm"]).click()
            await until(lambda: not directory.exists())
            assert broken.exists()

    asyncio.run(scenario())


def test_conditions_and_security(tmp_path):
    async def scenario():
        directory = await experiment(tmp_path)
        repo = ResultsRepository(tmp_path)
        result = repo.read(directory)
        groups = results_view.condition_groups(result, repo)
        assert len(groups) == 1 and sum(map(len, groups.values())) == 8
        instance = next(iter(result.instances.values()))
        instance["metadata"]["config"]["candidates"]["radius_m"] = 99
        groups = results_view.condition_groups(result, repo)
        assert len(groups) == 2
        result.instances.clear()
        assert not results_view.condition_groups(result, repo)
        outside = tmp_path / "outside"
        outside.mkdir()
        with pytest.raises(ValueError):
            results_view.prepare_summarize(repo, outside)
        with pytest.raises(ValueError):
            repo.delete(outside)

    asyncio.run(scenario())


def test_summarize_rejects_symlinked_input(tmp_path):
    directory = tmp_path / "results" / "name" / "stamp"
    directory.mkdir(parents=True)
    outside = tmp_path / "secret.json"
    outside.write_text("{}", encoding="utf-8")
    try:
        (directory / "experiment.json").symlink_to(outside)
    except OSError as exc:
        pytest.skip(str(exc))
    with pytest.raises(ValueError):
        results_view.prepare_summarize(ResultsRepository(tmp_path), directory)
    assert outside.read_text(encoding="utf-8") == "{}"


def test_empty_damaged_folder_is_discovered(tmp_path):
    directory = tmp_path / "results" / "damaged" / "stamp"
    directory.mkdir(parents=True)
    result = ResultsRepository(tmp_path).list_experiments()
    assert len(result) == 1 and result[0].path == directory and result[0].errors


def test_invalid_status_type_does_not_break_history(tmp_path):
    directory = tmp_path / "results" / "damaged" / "stamp"
    directory.mkdir(parents=True)
    (directory / "status.json").write_text('{"status":[]}', encoding="utf-8")
    result = ResultsRepository(tmp_path).list_experiments()
    assert len(result) == 1 and result[0].partial and result[0].errors


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
def test_summarize_rejects_junction_input(tmp_path):
    directory = tmp_path / "results" / "name" / "stamp"
    directory.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = directory / "instances"
    process = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                             capture_output=True, check=False)
    if process.returncode:
        pytest.skip("Nie można utworzyć junction.")
    with pytest.raises(ValueError):
        results_view.prepare_summarize(ResultsRepository(tmp_path), directory)
    assert not list(outside.iterdir())
