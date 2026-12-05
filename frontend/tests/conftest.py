import pytest

from wapopt_gui import app
from wapopt_gui.settings import Settings


@pytest.fixture(autouse=True)
def isolate_gui_state(tmp_path, monkeypatch):
    """Never let a test select or clean up the user's real workspace/storage."""
    monkeypatch.setattr(app, "DEFAULT_WORKSPACE", tmp_path)
    monkeypatch.setattr(app.Storage, "path", tmp_path / "nicegui")
    monkeypatch.setitem(app.nicegui_app.state._state, "settings", Settings(tmp_path))
    monkeypatch.setitem(app.nicegui_app.state._state, "wizard_storage", {})
