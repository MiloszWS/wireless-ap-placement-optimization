import ast
import copy
import json
from pathlib import Path

import pytest

from wapopt.config import ConfigError
from wapopt.experiments import run_experiment
from wapopt_gui.services import backend_api
from wapopt_gui.state.presets import network_preset


@pytest.mark.parametrize(("changes", "message"), [
    ({"name": "../escape"}, "name"),
    ({"seeds": {"start": True, "count": 1}}, "seeds"),
    ({"sweep": {"seed": [1]}}, "sweep"),
    ({"sweep": {"area.no_such_key": [1]}}, "area.no_such_key"),
    ({"sweep": {"area.width_m": [0]}}, "area.width_m"),
    ({"algorithms": [{"name": "greedy"}, {"name": "greedy"}]}, "duplicate"),
    ({"algorithms": [{"name": "greedy", "params": {"time_limit_s": 2}}],
      "time_limit_s": 1}, "time_limit_s"),
    ({"base_scenario": "missing.json"}, "base_scenario"),
])
def test_gui_and_runner_reject_same_invalid_config(tmp_path, changes, message):
    data = {
        "name": "boundary", "base_scenario": network_preset("micro").to_dict(),
        "seeds": {"start": 0, "count": 1}, "sweep": {},
        "algorithms": [{"name": "greedy"}],
    }
    data.update(changes)
    original = copy.deepcopy(data)
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ConfigError, match=message) as gui_error:
        backend_api.validate_experiment(data, source_dir=tmp_path)
    with pytest.raises(ConfigError) as load_error:
        backend_api.load_experiment(path)
    with pytest.raises(ConfigError) as run_error:
        run_experiment(path, tmp_path / "out")
    assert str(gui_error.value) == str(load_error.value) == str(run_error.value)
    assert data == original
    assert not (tmp_path / "out").exists()


def test_non_json_sweep_value_is_reported(tmp_path):
    data = {
        "name": "boundary", "base_scenario": network_preset("micro").to_dict(),
        "seeds": {"start": 0, "count": 1},
        "sweep": {"area.width_m": [float("nan")]},
        "algorithms": [{"name": "greedy"}],
    }
    with pytest.raises(ConfigError, match="sweep"):
        backend_api.scenario_variants(data, source_dir=tmp_path)


def test_bridge_does_not_import_private_backend_names():
    path = Path(backend_api.__file__)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("wapopt."):
            assert all(not alias.name.startswith("_") for alias in node.names)
