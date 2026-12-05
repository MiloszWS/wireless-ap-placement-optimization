import asyncio
import json

import pytest
from nicegui import ui
from nicegui.elements.upload_files import SmallFileUpload
from nicegui.testing import user_simulation

from wapopt_gui import app, texts
from wapopt_gui.instance_map import instance_figure
from wapopt_gui.services import backend_api
from wapopt_gui.services.job_runner import get_job_runner
from wapopt_gui.settings import Settings
from wapopt_gui.state.presets import network_preset
from wapopt_gui.state.session import dump_form, restore_form
from wapopt_gui.wizard import Wizard, _json_object, _number, _write_workspace


def test_state_roundtrip_and_decimals(tmp_path):
    form = network_preset("micro", "clustered")
    form.source_dir = tmp_path
    form.distribution.centers = [[1, 2], [3, 4], [5, 6]]
    assert restore_form(json.loads(json.dumps(dump_form(form)))) == form
    assert _number("1,25") == 1.25
    assert _number("12", integer=True) == 12
    assert _number("9007199254740993", integer=True) == 9007199254740993
    assert _number("18446744073709551616", integer=True, maximum=None) == 18446744073709551616
    for bad in ("nan", "inf", "1.5"):
        with pytest.raises(ValueError):
            _number(bad, integer=True)


def test_json_and_workspace_boundary(tmp_path):
    with pytest.raises(ValueError, match="Powtórzony"):
        _json_object(b'{"a": 1, "a": 2}')
    path = _write_workspace(tmp_path, "generated", ".json", b"{}")
    assert path.is_relative_to(tmp_path / "data" / "generated")
    with pytest.raises(ValueError):
        _write_workspace(tmp_path, "../../../outside", ".json", b"{}")


def test_map_includes_solution():
    instance = backend_api.generate(network_preset("micro").to_dict())
    result = backend_api.solve(instance, "greedy", {"time_limit_s": 1})
    figure = instance_figure(instance, result, show_ranges=True)
    assert len(figure.layout.shapes) == len(instance["candidates"])
    assert any(trace.name == "Przypisania" for trace in figure.data) == bool(result["solution"])


def test_nicegui_preset_and_refresh(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            await user.should_see("Użytkownicy: 189")
            user.find(texts.UI["micro"]).click()
            await user.should_see("Użytkownicy: 16")
            await user.open("/")
            await user.should_see("Użytkownicy: 16")
            user.find(texts.PAGES[1]).click()
            await user.should_see(texts.UI["placement"])
            user.find(texts.PAGES[2]).click()
            await user.should_see(texts.UI["generate"])
            seed = next(element for element in user.client.elements.values()
                        if isinstance(element, ui.input)
                        and element.props.get("label") == texts.UI["seed"])
            with user.client:
                seed.value = "11"
            user.find(texts.UI["generate"]).click()
            await user.should_see(texts.UI["check_unknown"], retries=150)
            user.find(texts.UI["save_instance"]).click()
            for _ in range(100):
                paths = list((tmp_path / "data" / "generated").glob("*.json"))
                if paths:
                    break
                await asyncio.sleep(0.05)
            assert len(paths) == 1
            saved = json.loads(paths[0].read_text(encoding="utf-8"))
            expected_form = network_preset("micro")
            expected_form.seed = 11
            expected = backend_api.generate(expected_form.to_dict())
            assert saved["instance_id"] == expected["instance_id"]
            assert saved["users"] == expected["users"]
            assert saved["candidates"] == expected["candidates"]
            user.find(texts.UI["solve"]).click()
            await user.should_see("Walidacja:", retries=300)

    asyncio.run(scenario())


def test_nicegui_cancel_solve(tmp_path, monkeypatch):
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
            upload = next(element for element in user.client.elements.values()
                          if isinstance(element, ui.upload)
                          and element.props.get("label") == texts.UI["load"])
            await upload.handle_uploads([SmallFileUpload(
                "scenario.json", "application/json", json.dumps(config).encode())])
            await user.should_see("Kandydaci AP: 32", retries=100)
            user.find(texts.PAGES[2]).click()
            user.find(texts.UI["generate"]).click()
            await user.should_see(texts.UI["check_unknown"], retries=150)
            user.find(texts.UI["algorithm"]).click()
            user.find("exact").click()
            user.find(texts.UI["solve"]).click()
            runner = get_job_runner(tmp_path)
            for _ in range(200):
                if runner.snapshot("solve").status == "running":
                    break
                await asyncio.sleep(0.05)
            assert runner.snapshot("solve").status == "running"
            user.find(texts.UI["stop"]).click()
            await asyncio.wait_for(runner.wait("solve"), timeout=15)
            assert runner.snapshot("solve").status == "cancelled"
            await user.should_see("Stan: przerwano", retries=100)

    asyncio.run(scenario())


def test_nicegui_csv_and_json_upload(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.PAGES[1]).click()
            user.find(texts.UI["placement"]).click()
            user.find(texts.UI["file"]).click()
            await user.should_see(texts.UI["upload_csv"])
            upload = next(element for element in user.client.elements.values()
                          if isinstance(element, ui.upload)
                          and element.props.get("label") == texts.UI["upload_csv"])
            await upload.handle_uploads([SmallFileUpload(
                "points.csv", "text/csv", b"id,x_m,y_m\none,1,1\ntwo,2,2\n")])
            await user.should_see("Kandydaci AP: 2", retries=100)
            await user.open("/")
            await user.should_see("Kandydaci AP: 2", retries=100)
            config = network_preset("small").to_dict()
            config["surprise"] = 1
            upload = next(element for element in user.client.elements.values()
                          if isinstance(element, ui.upload)
                          and element.props.get("label") == texts.UI["load"])
            await upload.handle_uploads([SmallFileUpload(
                "bad.json", "application/json", json.dumps(config).encode())])
            for _ in range(100):
                if any("surprise" in message for message in user.notify.messages):
                    break
                await asyncio.sleep(0.05)
            assert any("surprise" in message for message in user.notify.messages)
            await user.should_see("Kandydaci AP: 2")
            experiment = {
                "name": "test", "base_scenario": network_preset("small").to_dict(),
                "seeds": {"start": 10, "count": 2},
                "algorithms": [{"name": "greedy"}, {"name": "hybrid"}],
                "sweep": {"area": [{"width_m": 60}, {"width_m": 45}]},
                "time_limit_s": 1,
            }
            await upload.handle_uploads([SmallFileUpload(
                "settings.json", "application/json", json.dumps(experiment).encode())])
            await user.should_see("Instancji: 4", retries=100)
            await user.should_see("Przebiegów: 8")
            user.find(texts.UI["save"]).click()
            for _ in range(100):
                paths = list((tmp_path / "data" / "settings").glob("*.json"))
                if paths:
                    break
                await asyncio.sleep(0.05)
            assert len(paths) == 1
            saved = json.loads(paths[0].read_text(encoding="utf-8"))
            assert saved == experiment
            await user.open("/")
            await user.should_see("Instancji: 4", retries=100)

    asyncio.run(scenario())


def test_nicegui_edits_produce_valid_config(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.UI["count"]).click()
            user.find(texts.UI["fixed"]).click()
            await user.should_see(texts.UI["n"])
            user.find(texts.UI["distribution"]).click()
            user.find(texts.UI["clustered"]).click()
            await user.should_see(texts.UI["share"])
            demand = next(element for element in user.client.elements.values()
                          if isinstance(element, ui.select)
                          and element.props.get("label") == texts.UI["demand"])
            with user.client:
                demand.value = "constant"
            await user.should_see(texts.UI["value"])

            def set_input(label, value):
                element = next(element for element in user.client.elements.values()
                               if isinstance(element, ui.input)
                               and element.props.get("label") == label)
                with user.client:
                    element.value = value

            set_input(texts.UI["n"], "7")
            set_input(texts.UI["share"], "65,5")
            set_input(texts.UI["value"], "3,5")
            user.find(texts.PAGES[1]).click()
            user.find(texts.UI["placement"]).click()
            user.find(texts.UI["rows_cols"]).click()
            await user.should_see(texts.UI["rows"])
            set_input(texts.UI["rows"], "2")
            set_input(texts.UI["cols"], "3")
            user.find(texts.AP_PRESET_NAMES["efficient"]).click()
            await user.should_see("Kandydaci AP: 6")
            user.find(texts.UI["save"]).click()
            for _ in range(100):
                paths = list((tmp_path / "data" / "settings").glob("*.json"))
                if paths:
                    break
                await asyncio.sleep(0.05)
            assert len(paths) == 1
            config = json.loads(paths[0].read_text(encoding="utf-8"))["base_scenario"]
            backend_api.scenario_from_dict(config, source_dir=tmp_path)
            assert config["users"]["count"] == {"mode": "fixed", "n": 7}
            assert config["users"]["distribution"]["cluster_share"] == 0.655
            assert config["users"]["demand_mbps"]["value"] == 3.5
            assert config["candidates"]["placement"] == {
                "mode": "grid", "rows": 2, "cols": 3,
            }
            assert [entry["share"] for entry in config["candidates"]["types"]] == [0.5, 0.5]
            await user.open("/")
            await user.should_see("Użytkownicy: 7")
            await user.should_see("Kandydaci AP: 6")
            tabs = next(element for element in user.client.elements.values()
                        if isinstance(element, ui.tabs))
            assert tabs.value == texts.PAGES[1]

    asyncio.run(scenario())


def test_invalid_number_survives_reload_and_blocks_save(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            width = next(element for element in user.client.elements.values()
                         if isinstance(element, ui.input)
                         and element.props.get("label") == texts.UI["width"])
            with user.client:
                width.value = "niepoprawne"
            user.find(texts.UI["save"]).click()
            await asyncio.sleep(0.2)
            assert not list((tmp_path / "data" / "settings").glob("*.json"))
            await user.open("/")
            width = next(element for element in user.client.elements.values()
                         if isinstance(element, ui.input)
                         and element.props.get("label") == texts.UI["width"])
            assert width.value == "niepoprawne"
            with user.client:
                width.value = "60,5"
            user.find(texts.UI["save"]).click()
            for _ in range(100):
                paths = list((tmp_path / "data" / "settings").glob("*.json"))
                if paths:
                    break
                await asyncio.sleep(0.05)
            assert len(paths) == 1
            config = json.loads(paths[0].read_text(encoding="utf-8"))
            assert config["base_scenario"]["area"]["width_m"] == 60.5

    asyncio.run(scenario())


def test_clustered_network_settings_roundtrip_without_experiment_edit(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.UI["distribution"]).click()
            user.find(texts.UI["clustered"]).click()
            await user.should_see(texts.UI["share"])
            user.find(texts.UI["save"]).click()
            for _ in range(100):
                paths = list((tmp_path / "data" / "settings").glob("*.json"))
                if paths:
                    break
                await asyncio.sleep(0.05)
            saved = json.loads(paths[0].read_text(encoding="utf-8"))
            assert saved["base_scenario"]["users"]["distribution"]["mode"] == "clustered"
            user.find(texts.UI["distribution"]).click()
            user.find(texts.UI["uniform"]).click()
            upload = next(element for element in user.client.elements.values()
                          if isinstance(element, ui.upload)
                          and element.props.get("label") == texts.UI["load"])
            await upload.handle_uploads([SmallFileUpload(
                "saved.json", "application/json", json.dumps(saved).encode())])
            await user.should_see(texts.UI["share"])
            user.find(texts.PAGES[3]).click()
            for _ in range(100):
                choices = [e for e in user.client.elements.values()
                           if isinstance(e, ui.checkbox) and e.text == texts.UI["clustered"]]
                if choices and choices[-1].value:
                    break
                await asyncio.sleep(0.05)
            assert choices[-1].value, user.notify.messages

    asyncio.run(scenario())


def test_experiment_distribution_selection_keeps_network_roundtrip(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            user.find(texts.UI["distribution"]).click()
            user.find(texts.UI["clustered"]).click()
            await user.should_see(texts.UI["share"])
            user.find(texts.PAGES[3]).click()
            uniform = next(e for e in user.client.elements.values()
                           if isinstance(e, ui.checkbox) and e.text == texts.UI["uniform"])
            with user.client:
                uniform.value = True
            user.find(texts.UI["save"]).click()
            for _ in range(100):
                paths = list((tmp_path / "data" / "settings").glob("*.json"))
                if paths:
                    break
                await asyncio.sleep(0.05)
            saved = json.loads(paths[0].read_text(encoding="utf-8"))
            assert saved["base_scenario"]["users"]["distribution"]["mode"] == "clustered"
            assert set(saved["sweep"]["users.distribution.mode"]) == {"uniform", "clustered"}
            user.find(texts.PAGES[0]).click()
            user.find(texts.UI["distribution"]).click()
            user.find(texts.UI["uniform"]).click()
            upload = next(e for e in user.client.elements.values() if isinstance(e, ui.upload)
                          and e.props.get("label") == texts.UI["load"])
            await upload.handle_uploads([SmallFileUpload(
                "saved.json", "application/json", json.dumps(saved).encode())])
            await user.should_see(texts.UI["share"])
            user.find(texts.PAGES[3]).click()
            for name in ("uniform", "clustered"):
                check = next(e for e in user.client.elements.values()
                             if isinstance(e, ui.checkbox) and e.text == texts.UI[name])
                assert check.value

    asyncio.run(scenario())


@pytest.mark.parametrize("multiple", [False, True])
def test_load_absolute_base_path_and_save(tmp_path, monkeypatch, multiple):
    async def scenario():
        folder = tmp_path / "scenarios"
        folder.mkdir()
        (folder / "points.csv").write_text("id,x_m,y_m\none,1,1\n", encoding="utf-8")
        base = network_preset("micro", "clustered").to_dict()
        base["candidates"]["placement"] = {"mode": "file", "path": "points.csv"}
        base_path = folder / "base.json"
        base_path.write_text(json.dumps(base), encoding="utf-8")
        experiment = {
            "name": "path_test", ("base_scenarios" if multiple else "base_scenario"):
                [str(base_path)] if multiple else str(base_path),
            "seeds": {"start": 2, "count": 3},
            "algorithms": [{"name": "greedy", "params": {"criterion": "demand"}}],
            "sweep": {"users.count": [{"mode": "fixed", "n": 2}]},
            "time_limit_s": 3,
        }
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            upload = next(e for e in user.client.elements.values() if isinstance(e, ui.upload)
                          and e.props.get("label") == texts.UI["load"])
            await upload.handle_uploads([SmallFileUpload(
                "settings.json", "application/json", json.dumps(experiment).encode())])
            await user.should_see("Instancji: 3", retries=100)
            await user.should_see("Kandydaci AP: 1", retries=100)
            user.find(texts.UI["save"]).click()
            for _ in range(100):
                paths = list((tmp_path / "data" / "settings").glob("*.json"))
                if paths:
                    break
                await asyncio.sleep(0.05)
            saved = json.loads(paths[0].read_text(encoding="utf-8"))
            assert saved["base_scenario"]["users"]["distribution"]["mode"] == "clustered"
            assert saved["base_scenario"]["candidates"]["placement"]["path"] == str(
                folder / "points.csv")
            for key in ("name", "seeds", "algorithms", "sweep", "time_limit_s"):
                assert saved[key] == experiment[key]

    asyncio.run(scenario())


def test_import_rejects_ambiguous_relative_and_multiple_bases(tmp_path, monkeypatch):
    async def scenario():
        base = network_preset("micro").to_dict()
        (tmp_path / "base.json").write_text(json.dumps(base), encoding="utf-8")
        experiment = {"name": "test", "base_scenario": "base.json",
                      "seeds": {"start": 0, "count": 1},
                      "algorithms": [{"name": "greedy"}]}
        monkeypatch.setattr(app.nicegui_app.state, "settings", Settings(tmp_path), raising=False)
        monkeypatch.setattr(app.Storage, "path", tmp_path / "storage")
        async with user_simulation(app.index) as user:
            await user.open("/")
            upload = next(e for e in user.client.elements.values() if isinstance(e, ui.upload)
                          and e.props.get("label") == texts.UI["load"])
            await upload.handle_uploads([SmallFileUpload(
                "settings.json", "application/json", json.dumps(experiment).encode())])
            for _ in range(100):
                if any(texts.UI["relative_base_unsupported"] in m for m in user.notify.messages):
                    break
                await asyncio.sleep(0.05)
            assert any(texts.UI["relative_base_unsupported"] in m for m in user.notify.messages)
            experiment.pop("base_scenario")
            experiment["base_scenarios"] = [base, network_preset("small").to_dict()]
            await upload.handle_uploads([SmallFileUpload(
                "settings.json", "application/json", json.dumps(experiment).encode())])
            for _ in range(100):
                if any(texts.UI["multiple_bases_unsupported"] in m for m in user.notify.messages):
                    break
                await asyncio.sleep(0.05)
            assert any(texts.UI["multiple_bases_unsupported"] in m for m in user.notify.messages)
            experiment.pop("base_scenarios")
            experiment["base_scenario"] = base
            experiment["seeds"]["count"] = 101
            await upload.handle_uploads([SmallFileUpload(
                "settings.json", "application/json", json.dumps(experiment).encode())])
            for _ in range(100):
                if any(texts.UI["repetitions_invalid"] in m for m in user.notify.messages):
                    break
                await asyncio.sleep(0.05)
            assert any(texts.UI["repetitions_invalid"] in m for m in user.notify.messages)
            await user.should_see("Użytkownicy: 189")

    asyncio.run(scenario())


def test_import_rejects_base_outside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    path = tmp_path / "base.json"
    path.write_text(json.dumps(network_preset("micro").to_dict()), encoding="utf-8")
    experiment = {"name": "test", "base_scenario": str(path),
                  "seeds": {"start": 0, "count": 1}, "algorithms": [{"name": "greedy"}]}
    wizard = Wizard.__new__(Wizard)
    wizard.workspace = workspace
    with pytest.raises(ValueError, match=texts.UI["base_outside_workspace"]):
        wizard.imported_experiment(experiment)
