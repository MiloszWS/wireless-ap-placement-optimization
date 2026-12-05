import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from wapopt_gui import texts
from wapopt_gui.services.results_repository import ResultsRepository


@dataclass(frozen=True)
class Settings:
    workspace: Path
    port: int = 8080
    native: bool = False


DEFAULT_WORKSPACE = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class FrontendSettings:
    dark_mode: bool = False
    repetitions: int = 20
    time_limit_s: float | None = None


def check_writable(directory: Path) -> None:
    probe = directory / f".wapopt-write-test-{uuid4().hex}"
    try:
        with probe.open("xb"):
            pass
        probe.unlink()
    except OSError as exc:
        raise ValueError(texts.SETTINGS["not_writable"].format(error=exc)) from exc


def validate_workspace(path: Path) -> Path:
    path = Path(path).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(texts.SETTINGS["path_invalid"])
    current = path
    while True:
        if ResultsRepository._is_link(current):
            raise ValueError(texts.SETTINGS["link_invalid"].format(path=current))
        if current == current.parent:
            break
        current = current.parent
    if not path.is_dir():
        raise ValueError(texts.SETTINGS["directory_required"])
    path = path.resolve()
    for directory in (path, path / "data", path / "results"):
        if ResultsRepository._is_link(directory):
            raise ValueError(texts.SETTINGS["link_invalid"].format(path=directory))
        if directory != path and not directory.exists():
            continue
        if not directory.is_dir():
            raise ValueError(texts.SETTINGS["directory_invalid"].format(path=directory))
        check_writable(directory)
    return path


def _validate(data: object, workspace: Path) -> FrontendSettings:
    required = {"format", "workspace", "dark_mode", "repetitions", "time_limit_s"}
    if (not isinstance(data, dict) or not required <= set(data)
            or set(data) - required - {"selected_workspace"}
            or data["format"] != "wapopt-gui-settings-v1"
            or data["workspace"] != str(workspace)
            or ("selected_workspace" in data and not isinstance(data["selected_workspace"], str))):
        raise ValueError(texts.SETTINGS["file_invalid"])
    limit = data["time_limit_s"]
    if (type(data["dark_mode"]) is not bool or type(data["repetitions"]) is not int
            or not 1 <= data["repetitions"] <= 100
            or (limit is not None and (type(limit) not in (int, float)
                                      or not math.isfinite(limit) or limit < 0))):
        raise ValueError(texts.SETTINGS["file_invalid"])
    return FrontendSettings(data["dark_mode"], data["repetitions"], limit)


def _read_frontend_settings(workspace: Path) -> tuple[FrontendSettings, str | None]:
    repo = ResultsRepository(workspace)
    path = repo._inside(workspace / "frontend_settings.json", workspace)
    if not path.exists():
        return FrontendSettings(), None
    try:
        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError(texts.SETTINGS["file_invalid"])
                result[key] = value
            return result

        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
        settings = _validate(data, workspace)
        return settings, data.get("selected_workspace")
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise ValueError(texts.SETTINGS["read_error"].format(path=path, error=exc)) from exc


def load_frontend_settings(workspace: Path) -> FrontendSettings:
    return _read_frontend_settings(workspace)[0]


def selected_workspace(workspace: Path) -> Path:
    visited = set()
    while True:
        workspace = validate_workspace(workspace)
        if workspace in visited or len(visited) >= 100:
            raise ValueError(texts.SETTINGS["workspace_cycle"])
        visited.add(workspace)
        _, selected = _read_frontend_settings(workspace)
        if selected is None:
            return workspace
        workspace = Path(selected)


def save_frontend_settings(workspace: Path, settings: FrontendSettings, *,
                           selected: Path | None = None) -> None:
    workspace = validate_workspace(workspace)
    repo = ResultsRepository(workspace)
    path = repo._inside(workspace / "frontend_settings.json", workspace)
    data = {"format": "wapopt-gui-settings-v1", "workspace": str(workspace),
            "dark_mode": settings.dark_mode, "repetitions": settings.repetitions,
            "time_limit_s": settings.time_limit_s}
    if selected is not None:
        data["selected_workspace"] = str(validate_workspace(selected))
    _validate(data, workspace)
    original = path.read_bytes() if path.exists() else None
    if original is not None:
        load_frontend_settings(workspace)
    temp = repo._inside(workspace / f".frontend-settings-{uuid4().hex}.tmp", workspace)
    try:
        with temp.open("xb") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, indent=2,
                                    allow_nan=False).encode("utf-8"))
        repo._inside(path, workspace)
        if original is None:
            # Exclusive creation prevents replacing a file created by another program.
            with path.open("xb") as stream:
                stream.write(temp.read_bytes())
        else:
            if path.read_bytes() != original:
                raise ValueError(texts.SETTINGS["file_changed"])
            os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()
