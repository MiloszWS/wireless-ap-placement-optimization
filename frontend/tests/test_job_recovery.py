import asyncio
import json
import os
import sys
import threading
import weakref

import pytest

from test_job_runner import config, until
from wapopt_gui.services import job_runner
from wapopt_gui.services.job_runner import JobRunner, get_job_runner


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    monkeypatch.setattr(job_runner, "_runners", weakref.WeakSet())
    monkeypatch.setattr(job_runner, "_runner_cache", {})
    monkeypatch.setattr(job_runner, "_owner", None)


def artifact(tmp_path, *, metadata=True):
    directory = tmp_path / "results" / "runner" / "timestamp"
    directory.mkdir(parents=True)
    status = {"status": "running", "started_at": "start", "completed_runs": 3}
    (directory / "status.json").write_text(json.dumps(status), encoding="utf-8")
    if metadata:
        identity = {"format": 1, "pid": os.getpid(),
                    "create_time": job_runner._creation_time(os.getpid()),
                    "started_at": "start"}
        (directory / ".gui-process.json").write_text(json.dumps(identity), encoding="utf-8")
    return directory


def status(directory):
    return json.loads((directory / "status.json").read_text(encoding="utf-8"))


def test_live_identity_and_pid_reuse(tmp_path):
    directory = artifact(tmp_path)
    runner = JobRunner(tmp_path)
    assert asyncio.run(runner.uncertain_running()) == [directory]
    with pytest.raises(RuntimeError, match="live or uncertain"):
        asyncio.run(runner.start(config()))
    assert status(directory)["status"] == "running"
    marker = directory / ".gui-process.json"
    identity = json.loads(marker.read_text(encoding="utf-8"))
    identity["create_time"] += 1
    marker.write_text(json.dumps(identity), encoding="utf-8")
    assert asyncio.run(runner.uncertain_running()) == []
    assert status(directory)["status"] == "cancelled"
    assert status(directory)["completed_runs"] == 3
    assert job_runner._process_state(os.getpid(), job_runner._creation_time(os.getpid())) == "live"


def test_live_launch_without_status_blocks_after_restart(tmp_path):
    directory = tmp_path / "data" / "gui_jobs" / "job-launch"
    directory.mkdir(parents=True)
    path = directory / "launch.json"
    data = {"format": 1, "pid": os.getpid(),
            "create_time": job_runner._creation_time(os.getpid()),
            "started_at": "launch", "launch_id": "a" * 32}
    path.write_text(json.dumps(data), encoding="utf-8")
    runner = get_job_runner(tmp_path)
    assert asyncio.run(runner.uncertain_running()) == [directory]
    with pytest.raises(RuntimeError, match="live or uncertain"):
        asyncio.run(runner.start(config()))
    data["create_time"] += 1
    path.write_text(json.dumps(data), encoding="utf-8")
    assert asyncio.run(runner.uncertain_running()) == []


def test_worker_cannot_start_without_parent_handshake(tmp_path):
    async def run():
        directory = tmp_path / "data" / "gui_jobs" / "job-launch"
        directory.mkdir(parents=True)
        env = os.environ.copy()
        env["WAPOPT_GUI_LAUNCH_ID"] = "a" * 32
        env["WAPOPT_GUI_LAUNCH_DIR"] = str(directory)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", "-u", "-m", "wapopt_gui.services.experiment_worker",
            "--workspace", str(tmp_path),
            "experiment", "--config", str(directory / "missing.json"),
            "--out", str(tmp_path / "results"), "--progress", "jsonl",
            cwd=job_runner._trusted_cwd(), env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        ready = json.loads(await asyncio.wait_for(process.stdout.readline(), 20))
        assert ready == {"event": "gui_ready", "launch_id": "a" * 32}
        assert (directory / "launch.json").is_file()
        process.stdin.close()
        _, stderr = await asyncio.wait_for(process.communicate(), 20)
        assert process.returncode == 1, stderr
        assert not (tmp_path / "results").exists()

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["missing", "denied", "invalid", "mismatch"])
def test_uncertainty_never_changes_status(tmp_path, monkeypatch, reason):
    directory = artifact(tmp_path, metadata=reason != "missing")
    marker = directory / ".gui-process.json"
    if reason == "denied":
        monkeypatch.setattr(job_runner, "_process_state", lambda *_: "uncertain")
    elif reason == "invalid":
        marker.write_text('{"pid": true}', encoding="utf-8")
    elif reason == "mismatch":
        data = json.loads(marker.read_text(encoding="utf-8"))
        data["started_at"] = "previous run"
        marker.write_text(json.dumps(data), encoding="utf-8")
    runner = JobRunner(tmp_path)
    assert asyncio.run(runner.uncertain_running()) == [directory]
    with pytest.raises(RuntimeError, match="uncertain"):
        asyncio.run(runner.resume(directory))
    assert status(directory)["status"] == "running"


def test_recovery_checks_identity_and_status_again(tmp_path, monkeypatch):
    directory = artifact(tmp_path)
    calls = []

    def changes(*_):
        calls.append(1)
        return "dead" if len(calls) == 1 else "live"

    monkeypatch.setattr(job_runner, "_process_state", changes)
    assert asyncio.run(JobRunner(tmp_path).uncertain_running()) == [directory]
    assert len(calls) == 2
    assert status(directory)["status"] == "running"


@pytest.mark.skipif(os.name != "nt", reason="Windows process API")
def test_windows_denied_and_missing_process(monkeypatch):
    def denied(_):
        error = OSError("access denied")
        error.winerror = 5
        raise error

    def missing(_):
        error = OSError("no such process")
        error.winerror = 87
        raise error

    monkeypatch.setattr(job_runner, "_windows_process", denied)
    assert job_runner._process_state(123, 123) == "uncertain"
    monkeypatch.setattr(job_runner, "_windows_process", missing)
    assert job_runner._process_state(123, 123) == "dead"


def test_recovery_rechecks_status_before_atomic_replace(tmp_path, monkeypatch):
    directory = artifact(tmp_path)
    path = directory / "status.json"
    original = job_runner._process_state

    def change_status(*args):
        data = status(directory)
        data["status"] = "finished"
        path.write_text(json.dumps(data), encoding="utf-8")
        return "dead"

    monkeypatch.setattr(job_runner, "_process_state", change_status)
    assert asyncio.run(JobRunner(tmp_path).uncertain_running()) == [directory]
    assert status(directory)["status"] == "finished"
    monkeypatch.setattr(job_runner, "_process_state", original)


def test_global_reservation_and_refresh(tmp_path, monkeypatch):
    async def run():
        first = get_job_runner(tmp_path / "first")
        second = get_job_runner(tmp_path / "second")
        entered, release = threading.Event(), threading.Event()
        prepare = first._prepare_experiment

        def delayed(value):
            entered.set()
            assert release.wait(10)
            return prepare(value)

        monkeypatch.setattr(first, "_prepare_experiment", delayed)
        task = asyncio.create_task(first.start(config()))
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            with pytest.raises(RuntimeError, match="already running"):
                await second.start(config())
            assert get_job_runner(tmp_path / "first") is first
        finally:
            release.set()
        await task
        assert get_job_runner(tmp_path / "first").snapshot().pid == first.snapshot().pid
        with pytest.raises(RuntimeError, match="already running"):
            await second.start(config())
        await first.wait()
        await second.start(config())
        assert (await second.wait()).status == "finished"

    asyncio.run(run())


def test_cancel_start_does_not_release_live_process(tmp_path, monkeypatch):
    async def run():
        first = JobRunner(tmp_path / "first")
        second = JobRunner(tmp_path / "second")
        entered, release = asyncio.Event(), asyncio.Event()
        original = asyncio.create_subprocess_exec

        async def delayed(*args, **kwargs):
            entered.set()
            await release.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed)
        task = asyncio.create_task(first.start(config()))
        await asyncio.wait_for(entered.wait(), 10)
        task.cancel()
        with pytest.raises(RuntimeError, match="already running"):
            await second.start(config())
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(RuntimeError, match="already running"):
            await second.start(config())
        assert (await asyncio.wait_for(first.wait(), 30)).status == "finished"

    asyncio.run(run())


def test_cancel_solve_start_keeps_cpu_reservation(tmp_path, monkeypatch):
    async def run():
        first = JobRunner(tmp_path / "first")
        second = JobRunner(tmp_path / "second")
        first.workspace.mkdir()
        instance = first.workspace / "instance.json"
        instance.write_text("{}", encoding="utf-8")
        entered, release = asyncio.Event(), asyncio.Event()
        original = asyncio.create_subprocess_exec

        async def delayed(*args, **kwargs):
            entered.set()
            await release.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed)
        task = asyncio.create_task(first.start_solve(instance, "greedy"))
        await asyncio.wait_for(entered.wait(), 10)
        task.cancel()
        with pytest.raises(RuntimeError, match="already running"):
            await second.start(config())
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(RuntimeError, match="already running"):
            await second.start(config())
        assert (await asyncio.wait_for(first.wait("solve"), 30)).status == "failed"
        await second.start(config())
        assert (await asyncio.wait_for(second.wait(), 30)).status == "finished"

    asyncio.run(run())


def test_solve_preparation_reserves_cpu(tmp_path, monkeypatch):
    async def run():
        first = JobRunner(tmp_path / "first")
        second = JobRunner(tmp_path / "second")
        first.workspace.mkdir()
        instance = first.workspace / "instance.json"
        instance.write_text("{}", encoding="utf-8")
        entered, release = threading.Event(), threading.Event()
        prepare = first._prepare_solve

        def delayed(value):
            entered.set()
            assert release.wait(10)
            return prepare(value)

        monkeypatch.setattr(first, "_prepare_solve", delayed)
        task = asyncio.create_task(first.start_solve(instance, "greedy"))
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            with pytest.raises(RuntimeError, match="already running"):
                await second.start(config())
        finally:
            release.set()
            await task
            await first.wait("solve")

    asyncio.run(run())


def test_reader_failure_does_not_release_cpu_before_process_exits(tmp_path, monkeypatch):
    async def run():
        first = JobRunner(tmp_path / "first")
        second = JobRunner(tmp_path / "second")
        first.workspace.mkdir()
        instance = first.workspace / "instance.json"
        instance.write_text("{}", encoding="utf-8")
        original = asyncio.create_subprocess_exec
        entered = asyncio.Event()

        async def substitute(*args, **kwargs):
            return await original(args[0], "-c", "import time; time.sleep(2)", **kwargs)

        async def failed_reader(*_):
            entered.set()
            raise OSError("read failed")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", substitute)
        monkeypatch.setattr(first, "_read_stdout", failed_reader)
        await first.start_solve(instance, "greedy")
        await asyncio.wait_for(entered.wait(), 10)
        with pytest.raises(RuntimeError, match="already running"):
            await second.start(config())
        result = await asyncio.wait_for(first.wait("solve"), 10)
        assert result.status == "failed" and result.error == "read failed"

    asyncio.run(run())


def test_solve_blocks_on_unrecovered_experiment(tmp_path):
    directory = artifact(tmp_path)
    instance = tmp_path / "instance.json"
    instance.write_text("{}", encoding="utf-8")
    runner = JobRunner(tmp_path)
    with pytest.raises(RuntimeError, match="live or uncertain"):
        asyncio.run(runner.start_solve(instance, "greedy"))
    assert status(directory)["status"] == "running"


@pytest.mark.parametrize("kind", ["experiment", "solve"])
def test_launch_failure_releases_cpu_reservation(tmp_path, monkeypatch, kind):
    async def run():
        runner = JobRunner(tmp_path)
        instance = tmp_path / "instance.json"
        instance.write_text("{}", encoding="utf-8")
        original = asyncio.create_subprocess_exec

        async def fail(*args, **kwargs):
            raise OSError("launch failed")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fail)
        with pytest.raises(OSError, match="launch failed"):
            if kind == "solve":
                await runner.start_solve(instance, "greedy")
            else:
                await runner.start(config())
        monkeypatch.setattr(asyncio, "create_subprocess_exec", original)
        await runner.start(config())
        assert (await asyncio.wait_for(runner.wait(), 30)).status == "finished"

    asyncio.run(run())


def test_restart_recovers_dead_process_and_resumes(tmp_path):
    async def run():
        runner = JobRunner(tmp_path)
        await runner.start(config(slow=True))
        await until(lambda: runner.snapshot().current is not None
                    and runner.snapshot().current["algorithm"] == "exact")
        directory = runner.snapshot().directory
        process = runner._processes["experiment"]
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/PID", str(process.pid), "/T", "/F",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            await killer.communicate()
            assert killer.returncode == 0
        else:
            process.terminate()
        await process.wait()
        await runner.wait()
        assert status(directory)["status"] == "running"
        restarted = get_job_runner(tmp_path)
        assert status(directory)["status"] == "cancelled"
        await restarted.resume(directory)
        done = await asyncio.wait_for(restarted.wait(), 30)
        assert done.status == "finished", done.error
        assert any(e.get("skipped") for e in done.events if e["event"] == "run_finished")

    asyncio.run(run())


def test_stop_before_started_finds_owned_directory(tmp_path, monkeypatch):
    async def run():
        runner = JobRunner(tmp_path)

        async def drain_without_events(kind, process, state):
            async for line in runner._lines(process.stdout):
                state.log.append(line)
                event = json.loads(line)
                if event.get("event") == "gui_ready":
                    assert event["launch_id"] == state._launch_id
                    process.stdin.write(b"1")
                    await process.stdin.drain()
                    process.stdin.close()

        monkeypatch.setattr(runner, "_read_stdout", drain_without_events)
        await runner.start(config(slow=True))
        await until(lambda: any(
            r.status and r.status["status"] == "running"
            for r in runner.repo.list_experiments()
        ))
        assert runner.snapshot().directory is None
        stopped = await runner.stop()
        assert stopped.status == "cancelled", stopped.error
        assert stopped.directory is not None
        assert status(stopped.directory)["status"] == "cancelled"

    asyncio.run(run())


def test_stop_before_any_directory_reports_uncertainty(tmp_path, monkeypatch):
    async def run():
        runner = JobRunner(tmp_path)
        original = asyncio.create_subprocess_exec

        async def substitute(*args, **kwargs):
            if "wapopt_gui.services.experiment_worker" in args:
                return await original(args[0], "-c", "import time; time.sleep(20)", **kwargs)
            return await original(*args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", substitute)
        await runner.start(config())
        stopped = await runner.stop()
        assert stopped.status == "failed"
        assert "uncertain" in stopped.error
        assert stopped.directory is None

    asyncio.run(run())


def test_stop_resume_before_started_preserves_cancelled_status(tmp_path, monkeypatch):
    async def run():
        runner = JobRunner(tmp_path)
        await runner.start(config())
        finished = await runner.wait()
        directory = finished.directory
        path = directory / "status.json"
        data = status(directory)
        data["status"] = "cancelled"
        path.write_text(json.dumps(data), encoding="utf-8")
        original = asyncio.create_subprocess_exec

        async def substitute(*args, **kwargs):
            if len(args) > 2 and args[1] == "-m":
                return await original(args[0], "-c", "import time; time.sleep(20)", **kwargs)
            return await original(*args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", substitute)
        await runner.resume(directory)
        stopped = await runner.stop()
        assert stopped.status == "cancelled", stopped.error
        assert status(directory) == data

    asyncio.run(run())
