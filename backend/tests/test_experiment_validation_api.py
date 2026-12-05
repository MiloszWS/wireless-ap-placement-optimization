import json
import os

import pytest

from wapopt.config import ConfigError
from wapopt.experiments import (
    load_experiment,
    resolve_scenario_path,
    run_experiment,
    scenario_variants,
    validate_experiment,
)


def test_variants_match_run_for_file_and_embedded_bases(tmp_path, base_config, monkeypatch):
    base_config["users"]["count"] = {"mode": "fixed", "n": 2}
    base_config["candidates"] = {
        "placement": {"mode": "grid", "rows": 1, "cols": 2},
        "radius_m": 1000, "capacity_mbps": 1000, "cost": 1,
    }
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps(base_config), encoding="utf-8")
    embedded = {**base_config, "scenario": "embedded"}
    data = {
        "name": "variants", "base_scenarios": [str(scenario), embedded],
        "seeds": {"start": base_config["seed"], "count": 1},
        "sweep": {"area": [{"width_m": 30, "height_m": 20}],
                  "users.count": [{"n": 3}]},
        "algorithms": [{"name": "greedy"}],
    }
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    import wapopt.experiments as module

    generate = module.generate_instance
    monkeypatch.setattr(module, "generate_instance", lambda _: pytest.fail("generated"))
    assert load_experiment(path) == data
    validate_experiment(data, source_dir=tmp_path)
    variants = scenario_variants(data, source_dir=tmp_path)
    assert [directory for _, directory in variants] == [tmp_path, tmp_path]
    assert not (tmp_path / "out").exists()
    monkeypatch.setattr(module, "generate_instance", generate)
    summary = run_experiment(path, tmp_path / "out")
    configs = [json.loads(p.read_text(encoding="utf-8"))["metadata"]["config"]
               for p in (summary.parent / "instances").glob("*.json")]
    assert sorted(configs, key=lambda x: x["scenario"]) == sorted(
        [config for config, _ in variants], key=lambda x: x["scenario"]
    )


def test_scenario_resolution_order_and_duplicate_aliases(tmp_path, base_config, monkeypatch):
    work = tmp_path / "work"
    source = tmp_path / "source"
    work.mkdir()
    source.mkdir()
    for directory in (work, source):
        (directory / "scenario.json").write_text(json.dumps(base_config), encoding="utf-8")
    monkeypatch.chdir(work)
    assert resolve_scenario_path("scenario.json", source_dir=source) == (
        work / "scenario.json"
    ).resolve()
    data = {
        "name": "aliases", "base_scenarios": ["scenario.json", str(work / "scenario.json")],
        "seeds": {"start": 0, "count": 1}, "algorithms": [{"name": "greedy"}],
    }
    with pytest.raises(ConfigError, match="duplicate paths"):
        validate_experiment(data, source_dir=source)
    if os.name == "nt":
        data["base_scenarios"] = [str(work / "scenario.json"),
                                  str(work / "scenario.json").upper()]
        with pytest.raises(ConfigError, match="duplicate paths"):
            validate_experiment(data, source_dir=source)
    for value, message in (("missing.json", "base_scenario"), ("bad\0path", "NUL"),
                           (str(tmp_path / "missing.json"), "missing.json")):
        data["base_scenarios"] = [value]
        with pytest.raises(ConfigError, match=message):
            validate_experiment(data, source_dir=source)


@pytest.mark.parametrize("text", [
    '{"name":"one","name":"two"}',
    '{"name": NaN}',
    '{"name": ',
])
def test_experiment_json_is_strict(tmp_path, text):
    path = tmp_path / "experiment.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid JSON"):
        load_experiment(path)
