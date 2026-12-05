"""Server-side, asynchronous CLI jobs. Use get_job_runner from UI callbacks."""

from __future__ import annotations

import asyncio
import codecs
import copy
import ctypes
import json
import math
import os
import statistics
import sys
import tempfile
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil

from wapopt_gui import texts
from wapopt_gui.services import backend_api
from wapopt_gui.services.results_repository import ResultsRepository


def _now() -> str:
    return datetime.now().astimezone().isoformat()


_guard = threading.RLock()
_owner: JobRunner | None = None
_runners: weakref.WeakSet[JobRunner] = weakref.WeakSet()
_runner_cache: dict[Path, JobRunner] = {}


def _windows_directory(function: str) -> str:
    from ctypes import wintypes

    api = getattr(ctypes.WinDLL("kernel32", use_last_error=True), function)
    api.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    api.restype = wintypes.UINT
    size = api(None, 0)
    if not size:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_unicode_buffer(size)
    if not api(buffer, size):
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.value


def _worker_environment() -> dict[str, str]:
    # Never inherit interpreter, loader, solver, config, or credential variables.
    if os.name == "nt":
        return {
            "SystemRoot": _windows_directory("GetWindowsDirectoryW"),
            "PATH": _windows_directory("GetSystemDirectoryW"),
        }
    return {}


def _trusted_cwd() -> str:
    return str(Path(sys.executable).absolute().parent)


def _windows_process(pid: int) -> tuple[int, bool]:
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [
        wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)
    ]
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000 | 0x00100000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        creation, exit_time, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exit_time),
                                      ctypes.byref(kernel_time), ctypes.byref(user_time)):
            raise ctypes.WinError(ctypes.get_last_error())
        wait = kernel.WaitForSingleObject(handle, 0)
        if wait not in (0, 0x102):
            raise ctypes.WinError(ctypes.get_last_error())
        return (creation.dwHighDateTime << 32 | creation.dwLowDateTime), wait == 0x102
    finally:
        kernel.CloseHandle(handle)


def _creation_time(pid: int) -> int | float:
    if os.name == "nt":
        return _windows_process(pid)[0]
    return psutil.Process(pid).create_time()


def _process_state(pid: int, created: int | float) -> str:
    try:
        if os.name == "nt":
            actual, alive = _windows_process(pid)
            return "live" if actual == created and alive else "dead"
        process = psutil.Process(pid)
        if process.create_time() != created:
            return "dead"
        if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE:
            return "dead"
        return "live"
    except psutil.NoSuchProcess:
        return "dead"
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 87:
            return "dead"
        return "uncertain"
    except psutil.Error:
        return "uncertain"


def _identity(data: Any) -> tuple[int, int | float, str]:
    if not isinstance(data, dict) or data.get("format") != 1:
        raise ValueError("Invalid process metadata")
    pid, created, started = data.get("pid"), data.get("create_time"), data.get("started_at")
    if (type(pid) is not int or pid <= 0 or isinstance(created, bool)
            or not isinstance(created, (int, float)) or not math.isfinite(created)
            or created <= 0 or not isinstance(started, str) or not started):
        raise ValueError("Invalid process metadata")
    return pid, created, started


def _safe_file(repo: ResultsRepository, directory: Path, name: str) -> Path:
    path = repo._inside(directory / name, directory)
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError(f"Unsafe file: {path}")
    return path


def _atomic_json(repo: ResultsRepository, directory: Path, name: str,
                 data: dict[str, Any], *, before_replace=None) -> None:
    path = _safe_file(repo, directory, name)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         prefix=".gui-status-", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        _safe_file(repo, directory, name)
        if before_replace is not None:
            before_replace()
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def record_process(workspace: Path, directory: Path, started_at: str) -> None:
    """Called by the experiment process before its first running status."""
    repo = ResultsRepository(workspace)
    directory = repo._inside(directory, repo.results_dir)
    path = _safe_file(repo, directory, ".gui-process.json")
    if path.exists():
        _identity(json.loads(path.read_text(encoding="utf-8")))
    token = os.environ.get("WAPOPT_GUI_LAUNCH_ID", "")
    if len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("Invalid launch identity")
    data = {"format": 1, "pid": os.getpid(), "launch_id": token,
            "create_time": _creation_time(os.getpid()), "started_at": started_at}
    _identity(data)
    _atomic_json(repo, directory, path.name, data)


def record_launch(workspace: Path, directory: Path) -> None:
    repo = ResultsRepository(workspace)
    root = repo._inside(repo.workspace / "data" / "gui_jobs", repo.workspace)
    directory = repo._inside(directory, root)
    if directory.parent != root or not directory.name.startswith("job-"):
        raise ValueError("Invalid launch directory")
    path = _safe_file(repo, directory, "launch.json")
    if path.exists():
        raise ValueError("Launch metadata already exists")
    token = os.environ.get("WAPOPT_GUI_LAUNCH_ID", "")
    if len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("Invalid launch identity")
    data = {"format": 1, "pid": os.getpid(), "create_time": _creation_time(os.getpid()),
            "started_at": "launch", "launch_id": token}
    _identity(data)
    _atomic_json(repo, directory, path.name, data)


@dataclass
class JobState:
    status: str = "idle"
    directory: Path | None = None
    config_path: Path | None = None
    pid: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    total_runs: int = 0
    total_instances: int = 0
    completed_runs: int = 0
    current: dict[str, Any] | None = None
    counts: dict[str, int] = field(default_factory=dict)
    runtimes: list[float] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    error: str | None = None
    notification: str | None = None
    returncode: int | None = None
    result_path: Path | None = None
    result: dict[str, Any] | None = None
    elapsed_s: float = 0.0
    current_elapsed_s: float = 0.0
    remaining_estimate_s: float | None = None
    _start_clock: float | None = field(default=None, repr=False)
    _end_clock: float | None = field(default=None, repr=False)
    _run_clock: float | None = field(default=None, repr=False)
    _expected_parent: Path | None = field(default=None, repr=False)
    _launch_id: str | None = field(default=None, repr=False)


class JobRunner:
    """Run at most one CPU-intensive job across this server."""

    def __init__(self, workspace: Path):
        self.repo = ResultsRepository(workspace)
        self.workspace = self.repo.workspace
        self._states = {"experiment": JobState(), "solve": JobState()}
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._pending_launches: dict[str, asyncio.Task] = {}
        self._stopping: dict[str, asyncio.Event] = {}
        self._cancelled: set[str] = set()
        self._locks = {"experiment": asyncio.Lock(), "solve": asyncio.Lock()}
        self._reservation: object | None = None
        self._retired = False
        with _guard:
            _runners.add(self)

    def snapshot(self, kind: str = "experiment") -> JobState:
        state = copy.deepcopy(self._states[kind])
        now = state._end_clock or time.monotonic()
        if state._start_clock is not None:
            state.elapsed_s = max(0.0, now - state._start_clock)
        if state._run_clock is not None:
            state.current_elapsed_s = max(0.0, now - state._run_clock)
        if state.runtimes:
            state.remaining_estimate_s = statistics.median(state.runtimes) * max(
                0, state.total_runs - state.completed_runs
            )
        return state

    def _inside(self, path: Path, root: Path) -> Path:
        return self.repo._inside(path, root)

    def _check_tree(self, directory: Path) -> None:
        """Do not hand pre-existing links to a backend which writes artifacts."""
        def fail(exc: OSError) -> None:
            raise exc

        for root, dirs, files in os.walk(directory, followlinks=False, onerror=fail):
            for name in [*dirs, *files]:
                path = Path(root) / name
                self._inside(path, directory)
                if path.is_file() and path.stat().st_nlink != 1:
                    raise ValueError(f"Hard links are not allowed: {path}")

    def _check_config(self, config: dict[str, Any], source_dir: Path) -> None:
        if not isinstance(config, dict):
            raise ValueError("Experiment configuration must be an object")
        bases = config.get("base_scenarios", [config.get("base_scenario")])
        if not isinstance(bases, list) or not all(isinstance(b, dict) for b in bases):
            raise ValueError("Experiments require embedded scenarios")
        for scenario, _ in backend_api.scenario_variants(config, source_dir=source_dir):
            placement = scenario["candidates"]["placement"]
            if placement["mode"] == "file":
                path = Path(placement["path"])
                if not path.is_absolute():
                    raise ValueError("Candidate CSV path must be absolute inside workspace")
                path = self._inside(path, self.workspace)
                if not path.is_file():
                    raise ValueError(f"Candidate CSV does not exist: {path}")

    def _new_job_dir(self) -> Path:
        parent = self._inside(self.workspace / "data" / "gui_jobs", self.workspace)
        parent.mkdir(parents=True, exist_ok=True)
        self._inside(parent, self.workspace)
        return Path(tempfile.mkdtemp(prefix="job-", dir=parent))

    def _prepare_experiment(self, config: dict[str, Any]) -> Path:
        self._check_config(config, self.workspace)
        root = self.repo.results_dir
        self._inside(root / config["name"], root)
        directory = self._new_job_dir()
        path = directory / "experiment.json"
        with path.open("x", encoding="utf-8") as stream:
            json.dump(config, stream, ensure_ascii=False, indent=2, allow_nan=False)
        return path

    def _prepare_resume(self, directory: Path) -> tuple[Path, Path]:
        directory = self._inside(directory, self.repo.results_dir)
        if not directory.is_dir():
            raise ValueError("Resume directory does not exist")
        if len(directory.relative_to(self.repo.results_dir).parts) != 2:
            raise ValueError("Resume requires an experiment timestamp directory")
        self._check_tree(directory)
        path = self._inside(directory / "experiment.json", directory)
        status_path = self._inside(directory / "status.json", directory)
        status = json.loads(status_path.read_text(encoding="utf-8"))
        if status.get("status") not in {"cancelled", "failed"}:
            raise ValueError("Resume requires cancelled or failed status; running is uncertain")
        config = json.loads(path.read_text(encoding="utf-8"))
        self._check_config(config, path.parent)
        if directory.parent.name != config["name"]:
            raise ValueError("Resume directory does not match experiment name")
        return directory, path

    async def start(self, config: dict[str, Any]) -> JobState:
        async with self._locks["experiment"]:
            if self._retired:
                raise RuntimeError(texts.SETTINGS["workspace_changed"])
            reservation = self._reserve()
            try:
                await asyncio.to_thread(self._check_recovery)
                config = copy.deepcopy(config)
                path = await asyncio.to_thread(self._prepare_experiment, config)
                args = ["experiment", "--config", str(path), "--out",
                        str(self.repo.results_dir), "--progress", "jsonl"]
                return await self._launch_reserved(
                    "experiment", args, reservation, config_path=path,
                    _launch_directory=path.parent,
                    _expected_parent=self.repo.results_dir / config["name"])
            except BaseException:
                self._release_if_unlaunched("experiment", reservation)
                raise

    async def resume(self, directory: Path) -> JobState:
        async with self._locks["experiment"]:
            if self._retired:
                raise RuntimeError(texts.SETTINGS["workspace_changed"])
            reservation = self._reserve()
            try:
                await asyncio.to_thread(self._check_recovery)
                directory, path = await asyncio.to_thread(self._prepare_resume, directory)
                launch_directory = await asyncio.to_thread(self._new_job_dir)
                args = ["experiment", "--config", str(path), "--out",
                        str(self.repo.results_dir), "--progress", "jsonl",
                        "--resume-dir", str(directory)]
                return await self._launch_reserved(
                    "experiment", args, reservation, directory=directory, config_path=path,
                    _launch_directory=launch_directory,
                    _expected_parent=directory.parent)
            except BaseException:
                self._release_if_unlaunched("experiment", reservation)
                raise

    async def _launch_reserved(
        self, kind: str, args: list[str], reservation: object, **fields: Any,
    ) -> JobState:
        task = asyncio.create_task(self._launch(kind, args, reservation, **fields))
        self._pending_launches[kind] = task
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise
        finally:
            self._pending_launches.pop(kind, None)

    def _reserve(self) -> object:
        global _owner
        with _guard:
            if _owner is not None:
                raise RuntimeError("A CPU job is already running (experiment or preview solve)")
            _owner = self
            self._reservation = object()
            return self._reservation

    def _release(self, reservation: object) -> None:
        global _owner
        with _guard:
            if _owner is self and self._reservation is reservation:
                _owner = None
                self._reservation = None

    def _release_if_unlaunched(self, kind: str, reservation: object) -> None:
        task = self._tasks.get(kind)
        if task is None or task.done():
            self._release(reservation)

    def _check_recovery(self) -> None:
        with _guard:
            runners = list(_runners)
        for runner in runners:
            uncertain = runner._reconcile(reserved_by=self)
            if uncertain:
                raise RuntimeError(f"Running experiment is live or uncertain: {uncertain[0]}")

    def _prepare_solve(self, instance: Path) -> tuple[Path, Path]:
        instance = self._inside(instance, self.workspace)
        if not instance.is_file():
            raise ValueError("Instance file does not exist")
        output = self._new_job_dir() / "solution.json"
        return instance, output

    async def start_solve(
        self, instance: Path, algorithm: str, *, time_limit_s: float | None = None,
        params: dict[str, Any] | None = None,
    ) -> JobState:
        async with self._locks["solve"]:
            if self._retired:
                raise RuntimeError(texts.SETTINGS["workspace_changed"])
            reservation = self._reserve()
            try:
                await asyncio.to_thread(self._check_recovery)
                if algorithm not in backend_api.algorithm_names():
                    raise ValueError(f"Unknown algorithm: {algorithm}")
                params = params or {}
                if "time_limit_s" in params:
                    raise ValueError("Specify time_limit_s separately")
                arguments = []
                for key, value in params.items():
                    if not isinstance(key, str) or not key or "=" in key:
                        raise ValueError("Invalid parameter name")
                    arguments += ["--param", f"{key}={json.dumps(value, allow_nan=False)}"]
                if time_limit_s is not None:
                    arguments += ["--time-limit", json.dumps(time_limit_s, allow_nan=False)]
                instance, output = await asyncio.to_thread(self._prepare_solve, instance)
                args = ["solve", "--instance", str(instance), "--algorithm", algorithm,
                        "--out", str(output), *arguments]
                return await self._launch_reserved("solve", args, reservation,
                                                   result_path=output)
            except BaseException:
                self._release_if_unlaunched("solve", reservation)
                raise

    async def _launch(
        self, kind: str, args: list[str], reservation: object, **fields: Any,
    ) -> JobState:
        launch_directory = fields.pop("_launch_directory", None)
        state = JobState(status="starting", started_at=_now(),
                         _start_clock=time.monotonic(), **fields)
        self._states[kind] = state
        try:
            env = _worker_environment()
            if kind == "experiment":
                state._launch_id = uuid.uuid4().hex
                env["WAPOPT_GUI_LAUNCH_ID"] = state._launch_id
                env["WAPOPT_GUI_LAUNCH_DIR"] = str(launch_directory)
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-B", "-u", "-X", "utf8", "-m",
                "wapopt_gui.services.experiment_worker", "--workspace", str(self.workspace), *args,
                stdin=asyncio.subprocess.PIPE if kind == "experiment" else None,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=_trusted_cwd(), env=env,
            )
        except Exception as exc:
            state.status, state.error, state.notification = "failed", str(exc), "failed"
            state.finished_at, state._end_clock = _now(), time.monotonic()
            raise
        state.pid = process.pid
        state.status = "running"
        self._processes[kind] = process
        self._tasks[kind] = asyncio.create_task(self._monitor(kind, process, state, reservation))
        return self.snapshot(kind)

    async def _read_stdout(self, kind: str, process: asyncio.subprocess.Process,
                           state: JobState) -> None:
        assert process.stdout is not None
        async for line in self._lines(process.stdout):
            state.log.append(line)
            if kind != "experiment":
                continue
            try:
                event = json.loads(line)
                if not isinstance(event, dict) or not isinstance(event.get("event"), str):
                    raise ValueError("Expected event object")
                if event == {"event": "gui_ready", "launch_id": state._launch_id}:
                    if process.stdin is None:
                        raise ValueError("Missing worker handshake")
                    process.stdin.write(b"1")
                    await process.stdin.drain()
                    process.stdin.close()
                    continue
                self._event(state, event)
            except Exception as exc:
                state.error = f"Invalid progress event: {exc}: {line}"

    async def _read_stderr(self, process: asyncio.subprocess.Process,
                           state: JobState) -> None:
        assert process.stderr is not None
        async for line in self._lines(process.stderr):
            state.log.append("stderr: " + line)

    @staticmethod
    async def _lines(stream: asyncio.StreamReader):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        while chunk := await stream.read(65536):
            pending += decoder.decode(chunk)
            lines = pending.split("\n")
            pending = lines.pop()
            for line in lines:
                yield line.rstrip("\r")
        pending += decoder.decode(b"", final=True)
        if pending:
            yield pending.rstrip("\r")

    def _event(self, state: JobState, event: dict[str, Any]) -> None:
        name = event["event"]
        if name == "started":
            directory = self._inside(Path(event["experiment_dir"]), self.repo.results_dir)
            if directory.parent != state._expected_parent:
                raise ValueError("Backend returned an unexpected experiment directory")
            if state.directory is not None and directory != state.directory:
                raise ValueError("Backend returned a different resume directory")
            state.directory = directory
            state.total_runs = event["total_runs"]
            state.total_instances = event["total_instances"]
        elif name == "run_started":
            state.current = dict(event)
            state._run_clock = time.monotonic()
        elif name == "run_finished":
            state.completed_runs += 1
            status = event["status"]
            state.counts[status] = state.counts.get(status, 0) + 1
            if not event.get("skipped"):
                state.runtimes.append(float(event["runtime_s"]))
            state.current, state._run_clock = None, None
        elif name == "finished":
            state.completed_runs = event["completed_runs"]
            if state.directory is None:
                raise ValueError("Finished before started")
            state.result_path = self._inside(Path(event["summary_csv"]), state.directory)
        elif name == "failed":
            state.error = str(event["message"])
        state.events.append(event)

    async def _monitor(self, kind: str, process: asyncio.subprocess.Process,
                       state: JobState, reservation: object) -> None:
        try:
            results = await asyncio.gather(
                self._read_stdout(kind, process, state),
                self._read_stderr(process, state), process.wait(), return_exceptions=True,
            )
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            if kind in self._stopping:
                await self._stopping[kind].wait()
            state.returncode = process.returncode
            if kind in self._cancelled:
                self._cancelled.discard(kind)
                if kind == "experiment":
                    if state.directory is None:
                        state.directory = await asyncio.to_thread(
                            self._find_stopped_directory, state
                        )
                    if state.directory is None:
                        raise RuntimeError(
                            "Stopped before started; experiment directory is uncertain"
                        )
                    await asyncio.to_thread(self._cancel_owned, state)
                state.status = "cancelled"
            elif process.returncode != 0 or state.error:
                state.status = "failed"
                state.error = state.error or f"Process exited with code {process.returncode}"
            elif kind == "experiment" and not any(
                e["event"] == "finished" for e in state.events
            ):
                state.status, state.error = "failed", "Missing finished event"
            else:
                if kind == "solve":
                    state.result = await asyncio.to_thread(
                        self._read_solve_result, state.result_path
                    )
                state.status = "finished"
        except Exception as exc:
            state.status, state.error = "failed", str(exc)
        finally:
            state.current, state._run_clock = None, None
            state.finished_at, state._end_clock = _now(), time.monotonic()
            state.notification = state.status
            self._release(reservation)

    def _read_solve_result(self, path: Path) -> dict[str, Any]:
        path = self._inside(path, self.workspace)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Invalid solve result")
        return data

    def _find_stopped_directory(self, state: JobState) -> Path | None:
        if state._launch_id is None:
            return None
        matches = []
        for result in self.repo.list_experiments():
            try:
                path = _safe_file(self.repo, result.path, ".gui-process.json")
                data = json.loads(path.read_text(encoding="utf-8"))
                pid, created, started = _identity(data)
                if (data.get("launch_id") == state._launch_id
                        and _process_state(pid, created) == "dead"
                        and result.status and result.status.get("started_at") == started):
                    matches.append(result.path)
            except (OSError, UnicodeError, ValueError):
                continue
        return matches[0] if len(matches) == 1 else None

    def _cancel_owned(self, state: JobState) -> None:
        directory = state.directory
        path = _safe_file(self.repo, directory, "status.json")
        original = path.read_text(encoding="utf-8")
        status = json.loads(original)
        if status.get("status") == "cancelled":
            return
        metadata = _safe_file(self.repo, directory, ".gui-process.json")
        raw = metadata.read_text(encoding="utf-8")
        data = json.loads(raw)
        pid, created, started = _identity(data)
        if (data.get("launch_id") != state._launch_id
                or _process_state(pid, created) != "dead"
                or status.get("started_at") != started or status.get("status") != "running"):
            raise RuntimeError("Stopped experiment identity is uncertain")

        def verify():
            if (_safe_file(self.repo, directory, metadata.name).read_text(encoding="utf-8") != raw
                    or _safe_file(self.repo, directory, path.name).read_text(
                        encoding="utf-8") != original
                    or _process_state(pid, created) != "dead"):
                raise ValueError("Experiment changed during cancellation")

        status.update(status="cancelled", finished_at=_now())
        _atomic_json(self.repo, directory, path.name, status, before_replace=verify)

    async def stop(self, kind: str = "experiment") -> JobState:
        async with self._locks[kind]:
            task = self._tasks.get(kind)
            process = self._processes.get(kind)
            if task is None or task.done() or process is None:
                raise RuntimeError(f"No running {kind}")
            gate = asyncio.Event()
            self._stopping[kind] = gate
            try:
                if process.returncode is None:
                    if os.name == "nt":
                        # Keep the original process handle alive, preventing PID reuse.
                        owner = process._transport.get_extra_info("subprocess")
                        if owner is None or owner.poll() is not None:
                            raise RuntimeError("Process has already exited")
                        killer = await asyncio.create_subprocess_exec(
                            str(Path(_windows_directory("GetSystemDirectoryW")) / "taskkill.exe"),
                            "/PID", str(process.pid), "/T", "/F",
                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                            cwd=_trusted_cwd(), env=_worker_environment(),
                        )
                        stdout, stderr = await killer.communicate()
                        if killer.returncode != 0:
                            raise RuntimeError(
                                f"taskkill failed ({killer.returncode}): "
                                f"{(stderr or stdout).decode(errors='replace').strip()}"
                            )
                    else:
                        process.terminate()
                    self._cancelled.add(kind)
                    await process.wait()
            finally:
                gate.set()
                self._stopping.pop(kind, None)
            await task
            return self.snapshot(kind)

    async def wait(self, kind: str = "experiment") -> JobState:
        pending = self._pending_launches.get(kind)
        if pending is not None:
            await asyncio.shield(pending)
        task = self._tasks.get(kind)
        if task is not None:
            await asyncio.shield(task)
        return self.snapshot(kind)

    async def uncertain_running(self) -> list[Path]:
        """Recover confirmed dead jobs; report live or unprovable running jobs."""
        return await asyncio.to_thread(self._reconcile)

    def _reconcile(self, *, reserved_by: JobRunner | None = None) -> list[Path]:
        with _guard:
            uncertain = self._live_launches()
            results = self.repo.list_experiments()
            for result in results:
                if result.status is None:
                    if ((result.path / "status.json").exists()
                            or (result.path / ".gui-process.json").exists()
                            or any("status.json" in error for error in result.errors)
                            or any(error.startswith(f"{result.path}:") for error in result.errors)):
                        uncertain.append(result.path)
                    continue
                if result.status.get("status") != "running":
                    try:
                        metadata = _safe_file(self.repo, result.path, ".gui-process.json")
                        if metadata.exists():
                            pid, created, _ = _identity(json.loads(
                                metadata.read_text(encoding="utf-8")))
                            if _process_state(pid, created) != "dead":
                                uncertain.append(result.path)
                    except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
                        pass
                    continue
                if _owner is not None and _owner is not reserved_by:
                    if _owner is not self or result.path != self._states["experiment"].directory:
                        uncertain.append(result.path)
                    continue
                try:
                    directory = self._inside(result.path, self.repo.results_dir)
                    metadata = _safe_file(self.repo, directory, ".gui-process.json")
                    raw = metadata.read_text(encoding="utf-8")
                    pid, created, started = _identity(json.loads(raw))
                    path = _safe_file(self.repo, directory, "status.json")
                    original = path.read_text(encoding="utf-8")
                    status = json.loads(original)
                    if (status.get("status") != "running"
                            or status.get("started_at") != started
                            or _process_state(pid, created) != "dead"):
                        uncertain.append(directory)
                        continue

                    def verify():
                        if (_safe_file(self.repo, directory, metadata.name).read_text(
                                encoding="utf-8") != raw
                                or _safe_file(self.repo, directory, path.name).read_text(
                                    encoding="utf-8") != original
                                or _process_state(pid, created) != "dead"):
                            raise ValueError("Experiment changed during recovery")

                    status.update(status="cancelled", finished_at=_now())
                    _atomic_json(self.repo, directory, "status.json", status,
                                 before_replace=verify)
                except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
                    uncertain.append(result.path)
            return uncertain

    def _live_launches(self) -> list[Path]:
        root = self.repo._inside(self.workspace / "data" / "gui_jobs", self.workspace)
        if not root.exists():
            return []
        found = []
        try:
            directories = list(root.iterdir())
        except OSError:
            return [root]
        for directory in directories:
            try:
                directory = self._inside(directory, root)
                path = _safe_file(self.repo, directory, "launch.json")
                if not path.exists():
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                pid, created, _ = _identity(data)
                if (_owner is self and data.get("launch_id")
                        == self._states["experiment"]._launch_id):
                    continue
                if _process_state(pid, created) != "dead":
                    found.append(directory)
            except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
                found.append(directory)
        return found


def get_job_runner(workspace: Path) -> JobRunner:
    """Get the persistent runner for this workspace."""
    workspace = Path(workspace).expanduser().resolve()
    with _guard:
        if workspace not in _runner_cache:
            runner = JobRunner(workspace)
            runner._reconcile()
            _runner_cache[workspace] = runner
        return _runner_cache[workspace]
