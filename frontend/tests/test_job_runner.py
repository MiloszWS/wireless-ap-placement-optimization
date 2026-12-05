import asyncio
import csv
import json
import os
from pathlib import Path

import pytest

from wapopt_gui.services import backend_api
from wapopt_gui.services.job_runner import JobRunner, get_job_runner
from wapopt_gui.state.presets import network_preset


def config(*, slow=False):
    scenario = network_preset("micro").to_dict()
    scenario["users"]["count"] = {"mode": "fixed", "n": 10 if slow else 2}
    scenario["users"]["demand_mbps"] = {"mode": "constant", "value": 5}
    scenario["candidates"] = {
        "placement": {"mode": "grid", "rows": 4 if slow else 1, "cols": 8 if slow else 2},
        "radius_m": 1000, "capacity_mbps": 5 if slow else 1000, "cost": 1,
    }
    return {
        "name": "runner", "base_scenario": scenario,
        "seeds": {"start": 0, "count": 1}, "sweep": {},
        "algorithms": [{"name": "greedy"}, *([{"name": "exact"}] if slow else [])],
        "time_limit_s": 3 if slow else None,
    }


async def until(predicate, timeout=30):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.02)
    await asyncio.wait_for(poll(), timeout)


def rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.mark.parametrize("poison_environment", [False, True])
def test_workspace_and_environment_cannot_inject_code(tmp_path, monkeypatch, poison_environment):
    async def run():
        workspace = tmp_path / "workspace żółć ze spacją"
        workspace.mkdir()
        marker = tmp_path / "trap-executed"
        payload = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
        for package in ("wapopt", "wapopt_gui"):
            directory = workspace / package
            directory.mkdir()
            (directory / "__init__.py").write_text(payload, encoding="utf-8")
        poison = tmp_path / "poison"
        poison.mkdir()
        (poison / "sitecustomize.py").write_text(payload, encoding="utf-8")
        if poison_environment:
            monkeypatch.setenv("PYTHONPATH", str(poison))
            monkeypatch.setenv("PYTHONHOME", str(poison))
            monkeypatch.setenv("PYTHONINSPECT", "1")
            monkeypatch.setenv("PATH", str(poison))
            monkeypatch.setenv("LD_PRELOAD", str(poison / "library"))
            monkeypatch.setenv("MATPLOTLIBRC", str(poison / "matplotlibrc"))
            monkeypatch.setenv("WAPOPT_TEST_SECRET", "not-for-worker")

        original = asyncio.create_subprocess_exec
        launches = []

        async def checked_launch(*args, **kwargs):
            env = kwargs["env"]
            allowed = {"SystemRoot", "PATH"} if os.name == "nt" else set()
            allowed |= {"WAPOPT_GUI_LAUNCH_ID", "WAPOPT_GUI_LAUNCH_DIR"}
            assert set(env) <= allowed
            assert "-I" in args and "-X" in args and "utf8" in args
            assert kwargs["cwd"] != str(workspace)
            launches.append(1)
            return await original(*args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", checked_launch)
        runner = JobRunner(workspace)
        await runner.start(config())
        done = await asyncio.wait_for(runner.wait(), 30)
        assert not marker.exists()
        assert done.status == "finished", done.error
        instance = workspace / "instance.json"
        instance.write_text(backend_api.instance_json(
            backend_api.generate(config()["base_scenario"])), encoding="utf-8")
        await runner.start_solve(instance, "greedy")
        solved = await asyncio.wait_for(runner.wait("solve"), 30)
        assert solved.status == "finished", solved.error
        assert solved.result["algorithm"] == "greedy"
        assert len(launches) == 2
        assert not marker.exists()

    asyncio.run(run())


@pytest.mark.parametrize("first_kind", ["experiment", "solve"])
def test_experiment_and_solve_share_cpu_reservation(tmp_path, first_kind):
    async def run():
        runner = JobRunner(tmp_path)
        other = JobRunner(tmp_path / "other")
        instance = tmp_path / "instance.json"
        instance.write_text(backend_api.instance_json(
            backend_api.generate(config(slow=True)["base_scenario"])), encoding="utf-8")
        if first_kind == "experiment":
            await runner.start(config(slow=True))
            try:
                with pytest.raises(RuntimeError, match="already running"):
                    await runner.start_solve(instance, "greedy")
                with pytest.raises(RuntimeError, match="already running"):
                    await other.start_solve(instance, "greedy")
                await until(lambda: runner.snapshot().current is not None
                            and runner.snapshot().current["algorithm"] == "exact")
            finally:
                await runner.stop()
            await runner.start_solve(instance, "greedy")
            assert (await runner.wait("solve")).status == "finished"
        else:
            await runner.start_solve(instance, "exact", time_limit_s=6)
            try:
                with pytest.raises(RuntimeError, match="already running"):
                    await runner.start(config())
                with pytest.raises(RuntimeError, match="already running"):
                    await runner.resume(tmp_path / "not-a-resume-directory")
                with pytest.raises(RuntimeError, match="already running"):
                    await other.start(config())
            finally:
                await runner.stop("solve")
            await runner.start(config())
            assert (await runner.wait()).status == "finished"

    asyncio.run(run())


def test_full_cycle_and_singleton(tmp_path):
    async def run():
        runner = get_job_runner(tmp_path)
        assert get_job_runner(tmp_path) is runner
        initial = await runner.start(config())
        assert initial.status == "running"
        state = await asyncio.wait_for(runner.wait(), 30)
        assert state.status == "finished", state.error
        assert state.notification == "finished" and state.returncode == 0
        assert [e["event"] for e in state.events] == [
            "started", "instance_generated", "run_started", "run_finished", "finished"]
        assert state.completed_runs == state.total_runs == 1
        assert sum(state.counts.values()) == 1 and len(state.runtimes) == 1
        assert state.elapsed_s > 0 and state.remaining_estimate_s == 0
        assert state.directory.is_relative_to(tmp_path / "results")
        assert state.config_path.is_relative_to(tmp_path)
        assert json.loads((state.directory / "experiment.json").read_text(
            encoding="utf-8")) == config()
        assert len(rows(state.result_path)) == 1
        state.log.clear()
        assert runner.snapshot().log
    asyncio.run(run())


def test_cancel_real_work_and_resume(tmp_path, monkeypatch):
    async def run():
        marker = tmp_path / "trap-executed"
        for package in ("wapopt", "wapopt_gui"):
            directory = tmp_path / package
            directory.mkdir()
            (directory / "__init__.py").write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).touch()\n",
                encoding="utf-8")
        monkeypatch.setenv("PYTHONPATH", str(tmp_path))
        runner = JobRunner(tmp_path)
        await runner.start(config(slow=True))
        with pytest.raises(RuntimeError, match="already running"):
            await runner.start(config())
        await until(lambda: runner.snapshot().current is not None
                    and runner.snapshot().current["algorithm"] == "exact")
        assert runner.snapshot().completed_runs == 1
        await asyncio.sleep(0.2)
        assert runner.snapshot().current_elapsed_s >= 0.1
        stopped = await runner.stop()
        assert stopped.status == "cancelled", stopped.error
        assert stopped.returncode is not None
        assert json.loads((stopped.directory / "status.json").read_text(
            encoding="utf-8"))["status"] == "cancelled"
        assert len(rows(stopped.directory / "summary.csv")) == 1
        await runner.resume(stopped.directory)
        completed = await asyncio.wait_for(runner.wait(), 30)
        assert completed.status == "finished", completed.error
        finished = [e for e in completed.events if e["event"] == "run_finished"]
        assert [e.get("skipped", False) for e in finished] == [True, False]
        result_rows = rows(completed.result_path)
        assert len(result_rows) == len({row["run_id"] for row in result_rows}) == 2
        assert completed.directory == stopped.directory
        assert not marker.exists()
    asyncio.run(run())


def test_solve_finish_and_cancel(tmp_path):
    async def run():
        runner = JobRunner(tmp_path)
        instance = tmp_path / "instance.json"
        data = backend_api.generate(config(slow=True)["base_scenario"])
        instance.write_text(backend_api.instance_json(data), encoding="utf-8")
        await runner.start_solve(instance, "greedy")
        solved = await asyncio.wait_for(runner.wait("solve"), 30)
        assert solved.status == "finished", solved.error
        assert solved.result["algorithm"] == "greedy"
        assert solved.result_path.is_relative_to(tmp_path)
        await runner.start_solve(instance, "exact", time_limit_s=6)
        await asyncio.sleep(0.8)
        assert runner.snapshot("solve").status == "running"
        stopped = await runner.stop("solve")
        assert stopped.status == "cancelled", stopped.error
        assert stopped.returncode is not None
    asyncio.run(run())


@pytest.mark.skipif(os.name != "nt", reason="Windows taskkill error handling")
def test_taskkill_failure_is_reported_and_retryable(tmp_path, monkeypatch):
    async def run():
        runner = JobRunner(tmp_path)
        await runner.start(config(slow=True))
        await until(lambda: runner.snapshot().current is not None
                    and runner.snapshot().current["algorithm"] == "exact")
        original = asyncio.create_subprocess_exec

        class FailedTaskkill:
            returncode = 5

            async def communicate(self):
                return b"", b"access denied"

        async def fail_taskkill(*args, **kwargs):
            if Path(args[0]).name.lower() == "taskkill.exe":
                return FailedTaskkill()
            return await original(*args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_taskkill)
        with pytest.raises(RuntimeError, match="taskkill failed.*access denied"):
            await runner.stop()
        assert runner.snapshot().status == "running"
        monkeypatch.setattr(asyncio, "create_subprocess_exec", original)
        assert (await runner.stop()).status == "cancelled"
    asyncio.run(run())


def test_resume_rejects_hardlinks(tmp_path):
    async def run():
        runner = JobRunner(tmp_path)
        await runner.start(config())
        done = await runner.wait()
        status = done.directory / "status.json"
        data = json.loads(status.read_text(encoding="utf-8"))
        data["status"] = "cancelled"
        status.write_text(json.dumps(data), encoding="utf-8")
        source = tmp_path / "user-file"
        source.write_text("unchanged", encoding="utf-8")
        os.link(source, done.directory / "linked")
        with pytest.raises(ValueError, match="Hard links"):
            await runner.resume(done.directory)
        assert source.read_text(encoding="utf-8") == "unchanged"
    asyncio.run(run())


def test_resume_identity_failure_never_creates_new_experiment(tmp_path):
    async def run():
        runner = JobRunner(tmp_path)
        await runner.start(config())
        done = await runner.wait()
        directory = done.directory
        path = directory / "experiment.json"
        original = path.read_text(encoding="utf-8")
        status_path = directory / "status.json"
        status = json.loads(status_path.read_text(encoding="utf-8"))
        status["status"] = "cancelled"
        status_path.write_text(json.dumps(status), encoding="utf-8")
        modified = json.loads(original)
        modified["seeds"]["start"] = 1
        path.write_text(json.dumps(modified), encoding="utf-8")
        await runner.resume(directory)
        failed = await asyncio.wait_for(runner.wait(), 30)
        assert failed.status == "failed" and "identity" in failed.error
        assert list(directory.parent.iterdir()) == [directory]
        assert json.loads(status_path.read_text(encoding="utf-8"))["status"] == "cancelled"
        path.write_text(original, encoding="utf-8")
        await runner.resume(directory)
        resumed = await asyncio.wait_for(runner.wait(), 30)
        assert resumed.status == "finished", resumed.error
        assert len(rows(resumed.result_path)) == 1
    asyncio.run(run())


def test_validation_and_uncertain_running(tmp_path):
    async def run():
        runner = JobRunner(tmp_path)
        bad = config()
        bad["name"] = "../outside"
        with pytest.raises(ValueError):
            await runner.start(bad)
        bad = config()
        bad["base_scenario"] = "elsewhere.json"
        with pytest.raises(ValueError, match="embedded"):
            await runner.start(bad)
        with pytest.raises(ValueError):
            await runner.resume(tmp_path.parent)
        with pytest.raises(ValueError):
            await runner.start_solve(tmp_path.parent / "outside.json", "greedy")
        await runner.start(config())
        done = await runner.wait()
        status_path = done.directory / "status.json"
        status = json.loads(status_path.read_text(encoding="utf-8"))
        status["status"] = "running"
        status_path.write_text(json.dumps(status), encoding="utf-8")
        (done.directory / ".gui-process.json").unlink()
        other = JobRunner(tmp_path)
        assert await other.uncertain_running() == [done.directory]
        with pytest.raises(RuntimeError, match="uncertain"):
            await other.resume(done.directory)
        assert json.loads(status_path.read_text(encoding="utf-8"))["status"] == "running"
    asyncio.run(run())


def test_cli_failure_and_retry(tmp_path):
    async def run():
        runner = JobRunner(tmp_path)
        invalid_csv = tmp_path / "bad.csv"
        invalid_csv.write_text("invalid\n1\n", encoding="utf-8")
        bad = config()
        bad["base_scenario"]["candidates"]["placement"] = {
            "mode": "file", "path": str(invalid_csv)}
        await runner.start(bad)
        failed = await asyncio.wait_for(runner.wait(), 30)
        assert failed.status == "failed" and failed.error
        assert failed.notification == "failed" and failed.returncode != 0
        assert any("stderr:" in line for line in failed.log)
        await runner.start(config())
        assert (await asyncio.wait_for(runner.wait(), 30)).status == "finished"
    asyncio.run(run())


def test_parallel_pipe_drain_and_malformed_progress(tmp_path, monkeypatch):
    async def run():
        runner = JobRunner(tmp_path)
        original = asyncio.create_subprocess_exec
        script = (
            "import sys, threading\n"
            "def err():\n"
            "    sys.stderr.write('e' * 200000 + '\\n'); sys.stderr.flush()\n"
            "t = threading.Thread(target=err); t.start()\n"
            "sys.stdout.write('x' * 200000 + '\\n'); sys.stdout.flush()\n"
            "t.join()\n"
        )

        async def substitute(*args, **kwargs):
            return await original(args[0], "-u", "-c", script, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", substitute)
        await runner.start(config())
        state = await asyncio.wait_for(runner.wait(), 30)
        assert state.status == "failed"
        assert "Invalid progress event" in state.error
        assert len(state.log[0]) >= 200000 or len(state.log[-1]) >= 200000
        assert any(line.startswith("stderr: ") and len(line) > 200000 for line in state.log)
    asyncio.run(run())


def test_reject_links_in_resume(tmp_path):
    async def run():
        runner = JobRunner(tmp_path)
        await runner.start(config())
        done = await runner.wait()
        status = done.directory / "status.json"
        data = json.loads(status.read_text(encoding="utf-8"))
        data["status"] = "cancelled"
        status.write_text(json.dumps(data), encoding="utf-8")
        try:
            (done.directory / "linked").symlink_to(tmp_path.parent, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"Cannot create symbolic links: {exc}")
        with pytest.raises(ValueError):
            await runner.resume(done.directory)
    asyncio.run(run())
