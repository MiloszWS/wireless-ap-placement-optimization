import ast
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from wapopt_gui import app, texts


def test_settings_defaults_and_options(tmp_path):
    settings = app.parse_settings([])
    assert settings.workspace == tmp_path
    assert settings.port == 8080
    assert not settings.native

    settings = app.parse_settings(
        ["--port", "8090", "--workspace", str(tmp_path), "--native"]
    )
    assert settings.workspace == tmp_path.resolve()
    assert settings.port == 8090
    assert settings.native


@pytest.mark.parametrize("port", ["0", "65536", "abc"])
def test_invalid_port(port):
    with pytest.raises(SystemExit) as exc:
        app.parse_settings(["--port", port])
    assert exc.value.code == 2


def test_workspace_cannot_be_a_file(tmp_path):
    path = tmp_path / "workspace"
    path.touch()
    with pytest.raises(SystemExit):
        app.parse_settings(["--workspace", str(path)])


def test_server_is_local_and_reload_is_disabled(monkeypatch, tmp_path):
    options = {}
    monkeypatch.setattr(sys, "argv", ["wapopt-gui", "--workspace", str(tmp_path)])
    monkeypatch.setattr(app.ui, "run", lambda **kwargs: options.update(kwargs))
    monkeypatch.setattr(app.socket, "socket", MagicMock())
    monkeypatch.setattr(app.tempfile, "tempdir", app.tempfile.tempdir)
    monkeypatch.setattr(app.Storage, "path", app.Storage.path)
    app.main()
    assert options == {
        "host": "127.0.0.1",
        "port": 8080,
        "title": texts.TITLE,
        "native": False,
        "reload": False,
    }
    assert app.Storage.path == tmp_path / "data" / "gui_storage"
    assert app.tempfile.tempdir == str(tmp_path / "data" / "gui_temp")
    assert app.nicegui_app.state.settings.workspace == tmp_path.resolve()


def test_occupied_port_has_hint(monkeypatch):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        monkeypatch.setattr(sys, "argv", ["wapopt-gui", "--port", str(port)])
        with pytest.raises(SystemExit, match="--port"):
            app.main()


def test_state_import_does_not_load_nicegui():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import wapopt_gui.state; assert 'nicegui' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_backend_has_no_frontend_imports():
    backend = Path(__file__).resolve().parents[2] / "backend" / "src" / "wapopt"
    for path in backend.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            assert all(
                name.split(".")[0] not in {"nicegui", "plotly", "wapopt_gui"}
                for name in modules
            ), path
