"""Live browser coverage; set WAPOPT_TEST_BROWSER to a local Chromium executable."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

import psutil
import pytest

from wapopt_gui import texts
from wapopt_gui.state.presets import network_preset

pytestmark = pytest.mark.skipif(
    not os.environ.get("WAPOPT_TEST_BROWSER"), reason="local Chromium not configured")


@pytest.mark.parametrize("kind", ["json", "csv"])
def test_browser_upload_413_and_valid_file(tmp_path, kind):
    playwright = pytest.importorskip("playwright.sync_api")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env.pop("NICEGUI_USER_SIMULATION", None)
    env.update({"TEMP": str(tmp_path), "TMP": str(tmp_path),
                "USERPROFILE": str(tmp_path), "APPDATA": str(tmp_path),
                "LOCALAPPDATA": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"})
    script = """
import wapopt_gui.app as app
@app.nicegui_app.post("/__upload_test_stop")
def stop():
    app.nicegui_app.shutdown()
    return {}
run = app.ui.run
app.ui.run = lambda **kwargs: run(show=False, **kwargs)
app.main()
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, "--workspace", str(workspace), "--port", str(port)],
        cwd=workspace, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise AssertionError(f"server exited: {process.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("server did not start")

        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.environ["WAPOPT_TEST_BROWSER"], headless=True,
                args=["--disable-background-networking", "--no-proxy-server"])
            try:
                page = browser.new_page()
                page.set_default_timeout(30000)
                page.route("**/*", lambda route: (
                    route.continue_() if route.request.url.startswith(base + "/") else route.abort()))
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                response = page.goto(base + "/")
                assert response.status == 200, (response.status, page.content()[:2000])

                def file_input():
                    if kind == "csv":
                        page.get_by_text(texts.PAGES[1], exact=True).first.click()
                        page.get_by_label(texts.UI["placement"], exact=True).click()
                        page.get_by_text(texts.UI["file"], exact=True).last.click()
                    result = page.locator(
                        f'input[type="file"][accept=".{kind}"]').first
                    try:
                        result.wait_for(state="attached", timeout=15000)
                    except playwright.TimeoutError as exc:
                        raise AssertionError((errors, page.content()[:2000])) from exc
                    return result

                upload = file_input()
                marker = b"upload-test-marker"

                def oversize(route):
                    body = route.request.post_data_buffer
                    assert marker in body
                    route.continue_(post_data=body.replace(marker, b"x" * 1_000_001))

                upload_url = "**/_nicegui/client/*/upload/*"
                page.route(upload_url, oversize)
                with page.expect_response(lambda response: "/upload/" in response.url) as response:
                    upload.set_input_files({
                        "name": f"settings.{kind}", "mimeType": "application/octet-stream",
                        "buffer": marker})
                assert response.value.status == 413
                page.get_by_text(texts.UI["upload_too_large"], exact=True).wait_for()
                page.unroute(upload_url, oversize)
                page.reload()
                upload = file_input()

                if kind == "csv":
                    data = b"id,x_m,y_m\none,1,1\n"
                else:
                    data = json.dumps(network_preset("small").to_dict()).encode()
                with page.expect_response(lambda response: "/upload/" in response.url) as response:
                    upload.set_input_files({
                        "name": f"valid.{kind}", "mimeType": "application/octet-stream",
                        "buffer": data})
                assert response.value.status == 200
                if kind == "csv":
                    page.get_by_text(texts.UI["csv_count"].format(count=1), exact=True).wait_for()
                else:
                    playwright.expect(page.get_by_label(
                        texts.UI["width"], exact=True)).to_have_value("60")
            finally:
                browser.close()
    finally:
        if process.poll() is None:
            with opener.open(urllib.request.Request(
                    base + "/__upload_test_stop", data=b"", method="POST"), timeout=10):
                pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            children = psutil.Process(process.pid).children(recursive=True)
            ids = [str(child.pid) for child in children] + [str(process.pid)]
            subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Stop-Process -Id " + ",".join(ids) + " -Force -ErrorAction SilentlyContinue"],
                check=False)
            process.wait(timeout=10)
