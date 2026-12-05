"""Opt-in browser regression: set WAPOPT_TEST_BROWSER to a local Chromium executable."""

import csv
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request

import psutil
import pytest

from wapopt_gui import texts
from wapopt_gui.state.presets import network_preset

pytestmark = pytest.mark.skipif(
    not os.environ.get("WAPOPT_TEST_BROWSER"), reason="local Chromium not configured")


def wait_for(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.1)
    raise AssertionError("timed out waiting for live server/job")


@pytest.mark.parametrize("cycle", range(3))
def test_live_start_stop_reload_and_untouched_hardlink(tmp_path, cycle):
    playwright = pytest.importorskip("playwright.sync_api")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    storage = workspace / "data" / "gui_storage"
    storage.mkdir(parents=True)
    victim = tmp_path / "user-data"
    victim.write_bytes(b"existing data - must not change")
    link = storage / "storage-user-existing.json.tmp"
    os.link(victim, link)
    legacy = storage / "storage-user-existing.json"
    legacy.write_bytes(b'{"legacy":"do not remove"}')
    before = victim.stat()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env.pop("NICEGUI_USER_SIMULATION", None)
    env.update({
        "NICEGUI_STORAGE_PATH": str(storage),
        "NICEGUI_REDIS_URL": "",
        "WAPOPT_WATCH_TMP": str(link),
        "WAPOPT_STOP_TOKEN": secrets.token_hex(24),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "APPDATA": str(tmp_path),
        "LOCALAPPDATA": str(tmp_path),
    })
    server_script = """
import os, sys
watched = os.path.normcase(os.path.abspath(os.environ["WAPOPT_WATCH_TMP"]))
def audit(event, args):
    if event not in {"open", "os.remove", "os.rename", "os.link"}:
        return
    for arg in args:
        if isinstance(arg, (str, bytes)) and os.path.normcase(
                os.path.abspath(os.fsdecode(arg))) == watched:
            print("WATCHED_TMP_ACCESSED", event, flush=True)
            raise PermissionError("test hardlink must not be accessed")
sys.addaudithook(audit)
import wapopt_gui.app as a
@a.nicegui_app.post("/__test_stop_" + os.environ["WAPOPT_STOP_TOKEN"])
def stop_server():
    a.nicegui_app.shutdown()
    return {"stopping": True}
run = a.ui.run
a.ui.run = lambda **kw: run(show=False, **kw)
a.main()
"""
    process = subprocess.Popen(
        [sys.executable, "-c", server_script,
         "--workspace", str(workspace), "--port", str(port)],
        cwd=workspace, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace")
    output = []
    reader = threading.Thread(target=lambda: output.extend(process.stdout), daemon=True)
    reader.start()
    try:
        def ready():
            if process.poll() is not None:
                raise AssertionError(f"server exited: {''.join(output)}")
            parent = psutil.Process(process.pid)
            for candidate in [parent, *parent.children(recursive=True)]:
                if any(c.status == psutil.CONN_LISTEN and c.laddr.port == port
                       for c in candidate.net_connections(kind="tcp")):
                    return True
            return False

        wait_for(ready)
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.environ["WAPOPT_TEST_BROWSER"], headless=True,
                args=["--disable-background-networking", "--no-proxy-server"])
            try:
                context = browser.new_context()
                context.route("**/*", lambda route: (
                    route.continue_() if route.request.url.startswith(
                        f"http://127.0.0.1:{port}/") else route.abort()))
                page = context.new_page()
                page.set_default_timeout(30000)
                page.goto(f"http://127.0.0.1:{port}/")
                config = network_preset("micro").to_dict()
                config["users"]["count"] = {"mode": "fixed", "n": 10}
                config["users"]["demand_mbps"] = {"mode": "constant", "value": 5}
                config["candidates"] = {
                    "placement": {"mode": "grid", "rows": 4, "cols": 8},
                    "radius_m": 1000, "capacity_mbps": 5, "cost": 1,
                }
                page.locator('input[type="file"]').first.set_input_files({
                    "name": "scenario.json", "mimeType": "application/json",
                    "buffer": json.dumps(config).encode(),
                })
                page.get_by_text("Kandydaci AP: 32", exact=False).first.wait_for()
                page.get_by_label(texts.UI["width"], exact=True).fill("177")
                page.get_by_text(texts.PAGES[3], exact=True).first.click()
                page.get_by_label(texts.UI["exp_name"], exact=True).fill(f"live_{cycle}")
                page.get_by_label(texts.UI["repetitions"], exact=True).fill("1")
                page.get_by_text("exact", exact=True).first.click()
                if cycle == 0:
                    page.get_by_text(texts.UI["limit_enabled"], exact=True).click()
                    page.get_by_label(texts.UI["limit"], exact=True).fill("20")
                page.get_by_text(texts.UI["start_experiment"], exact=True).click()
                page.get_by_text(texts.PAGES[4], exact=True).first.click()
                stop = page.get_by_role("button", name=texts.UI["stop"], exact=True)
                stop.wait_for(state="visible")
                wait_for(lambda: stop.is_enabled())
                if cycle == 0:
                    page.get_by_text("Bieżący przebieg:", exact=False).filter(
                        has_text="exact").first.wait_for()
                    greedy = wait_for(lambda: next(
                        (workspace / "results").glob("*/*/runs/*-greedy.json"), None))
                    greedy_before = greedy.read_bytes()
                page.reload()
                stop = page.get_by_role("button", name=texts.UI["stop"], exact=True)
                stop.wait_for(state="visible")
                wait_for(lambda: stop.is_enabled())
                stop.click()
                page.get_by_role("button", name=texts.UI["confirm"], exact=True).click()

                def cancelled():
                    for path in (workspace / "results").glob("*/*/status.json"):
                        status = json.loads(path.read_text(encoding="utf-8"))
                        if status.get("status") == "cancelled":
                            return path
                    return None

                cancelled_path = wait_for(cancelled, timeout=45)
                page.get_by_text("Stan: przerwano", exact=True).wait_for()
                if cycle == 0:
                    directory = cancelled_path.parent
                    old_select = page.get_by_label(
                        texts.UI["resume_folder"], exact=True).element_handle()
                    page.get_by_role("button", name=texts.UI["refresh_folders"],
                                     exact=True).click()
                    page.wait_for_function("(element) => !element.isConnected", arg=old_select)
                    page.get_by_label(texts.UI["resume_folder"], exact=True).click()
                    page.get_by_text(str(directory), exact=True).last.click()
                    page.get_by_role("button", name=texts.UI["resume"], exact=True).click()

                    def finished():
                        status = json.loads(cancelled_path.read_text(encoding="utf-8"))
                        return status if status.get("status") == "finished" else None

                    status = wait_for(finished, timeout=90)
                    assert status["completed_runs"] == status["total_runs"] == 2
                    with (directory / "summary.csv").open(
                            encoding="utf-8", newline="") as stream:
                        rows = list(csv.DictReader(stream))
                    assert len(rows) == len({row["run_id"] for row in rows}) == 2
                    assert greedy.read_bytes() == greedy_before
                    page.get_by_text("Stan: zakończono", exact=True).wait_for()
                    print(f"LIVE_RESUME directory={directory} unique_rows={len(rows)}")
                page.reload()
                page.get_by_text(texts.PAGES[3], exact=True).first.click()
                assert page.get_by_label(texts.UI["exp_name"], exact=True).input_value() == (
                    f"live_{cycle}")
                page.close()
                page = context.new_page()
                page.goto(f"http://127.0.0.1:{port}/")
                assert page.get_by_label(texts.UI["exp_name"], exact=True).input_value() == (
                    f"live_{cycle}")
                page.get_by_text(texts.PAGES[0], exact=True).first.click()
                assert float(page.get_by_label(texts.UI["width"], exact=True).input_value()) == 177
                context.close()
            finally:
                browser.close()
        assert ready()
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/__test_stop_{env['WAPOPT_STOP_TOKEN']}",
            data=b"", method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=10) as response:
            assert response.status == 200
        try:
            process.wait(timeout=10)
            assert process.returncode == 0
            print(f"cycle {cycle}: graceful server shutdown")
        except subprocess.TimeoutExpired:
            print(f"cycle {cycle}: forced server shutdown after timeout")
    finally:
        if process.poll() is None:
            parent = psutil.Process(process.pid)
            for child in reversed(parent.children(recursive=True)):
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass
            process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=20)
        reader.join(timeout=20)
    after = victim.stat()
    assert victim.read_bytes() == link.read_bytes() == b"existing data - must not change"
    assert (after.st_ino, after.st_nlink, after.st_mtime_ns, after.st_ctime_ns) == (
        before.st_ino, before.st_nlink, before.st_mtime_ns, before.st_ctime_ns)
    assert legacy.read_bytes() == b'{"legacy":"do not remove"}'
    assert sorted(p.name for p in storage.iterdir()) == [legacy.name, link.name]
    server_output = "".join(output)
    assert all(message not in server_output for message in (
        "WATCHED_TMP_ACCESSED", "WinError 5")), server_output
