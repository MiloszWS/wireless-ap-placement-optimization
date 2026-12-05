"""Opt-in real-browser micro experiment; WAPOPT_TEST_BROWSER is a local Chrome."""

import csv
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import asdict

import psutil
import pytest

from wapopt.instance import load_instance
from wapopt.solution import Solution
from wapopt.validation import validate_solution
from wapopt_gui import texts
from wapopt_gui.components.charts import analyze_results, results_figure
from wapopt_gui.services.backend_api import algorithm_names

pytestmark = pytest.mark.skipif(
    not os.environ.get("WAPOPT_TEST_BROWSER"), reason="local Chromium not configured")


def wait_for(predicate, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError("timed out waiting for server or experiment")


def check_chart_geometry(page, width):
    page.set_viewport_size({"width": width, "height": 1000})
    page.wait_for_function("""() => [...document.querySelectorAll('.js-plotly-plot')]
        .filter(el => el.layout?.meta?.notes).length === 2""")
    page.wait_for_timeout(500)  # Plotly debounces resize.
    geometry = page.evaluate("""() => [...document.querySelectorAll('.js-plotly-plot')]
        .filter(el => el.layout?.meta?.notes).map(el => {
            const rect = el.getBoundingClientRect();
            const annotations = [...el.querySelectorAll('.annotation')];
            const note = annotations.at(-1).getBoundingClientRect();
            const axes = [...el.querySelectorAll(
                '.xtick text, .ytick text, .g-xtitle text, .g-ytitle text')]
                .map(item => item.getBoundingClientRect());
            return {plot: [rect.left, rect.top, rect.right, rect.bottom],
                    note: [note.left, note.top, note.right, note.bottom],
                    axisBottom: Math.max(...axes.map(r => r.bottom)),
                    renderedWidth: el._fullLayout.width, clientWidth: el.clientWidth,
                    annotations: annotations.length};
        })""")
    for chart in geometry:
        assert chart["annotations"] == 2  # one panel title and one note
        assert chart["note"][1] >= chart["axisBottom"] + 4, chart
        assert chart["note"][0] >= chart["plot"][0], chart
        assert chart["note"][2] <= chart["plot"][2], chart
        assert chart["note"][3] <= chart["plot"][3], chart
        assert abs(chart["renderedWidth"] - chart["clientWidth"]) <= 2, chart
    print(f"CHART_GEOMETRY viewport={width} {geometry}")


def check_multiple_panels(page, workspace, tmp_path):
    directory = next((workspace / "results" / "browser_micro").iterdir())
    with (directory / "summary.csv").open(encoding="utf-8", newline="") as stream:
        original = list(csv.DictReader(stream))
    rows = [{**row, "instance_key": f"{panel}-{row['instance_key']}",
             "scenario": f"scenario-{panel}"}
            for panel in range(3) for row in original]
    figure = results_figure(analyze_results(rows, algorithm_names()), x="n", metric="cost")
    page.evaluate("""async figure => {
        const {Plotly} = await import('nicegui-plotly');
        const el = document.createElement('div');
        el.id = 'multi-panel-test';
        el.style.width = '800px';
        el.style.position = 'relative';
        el.style.zIndex = '9999';
        el.style.background = 'white';
        el.style.marginLeft = '320px';
        document.body.append(el);
        await Plotly.newPlot(el, figure.data, figure.layout, {responsive: false});
    }""", json.loads(figure.to_json()))
    for width in (800, 400, 256):
        geometry = page.evaluate("""async width => {
            const {Plotly} = await import('nicegui-plotly');
            const el = document.getElementById('multi-panel-test');
            el.style.width = `${width}px`;
            await Plotly.Plots.resize(el);
            const rect = el.getBoundingClientRect();
            const annotations = [...el.querySelectorAll('.annotation')]
                .map(item => item.getBoundingClientRect());
            const axes = [...el.querySelectorAll(
                '.xtick text, .ytick text, .g-xtitle text, .g-ytitle text')]
                .map(item => item.getBoundingClientRect());
            const overlaps = (a, b) => a.left < b.right && a.right > b.left &&
                a.top < b.bottom && a.bottom > b.top;
            return {annotations: annotations.length,
                    collisions: annotations.filter(a => axes.some(b => overlaps(a, b))).length,
                    note: [annotations.at(-1).left - rect.left,
                           annotations.at(-1).right - rect.left,
                           annotations.at(-1).bottom - rect.top],
                    size: [rect.width, rect.height], renderedWidth: el._fullLayout.width};
        }""", width)
        assert geometry["annotations"] == 4, geometry
        assert geometry["collisions"] == 0, geometry
        assert abs(geometry["renderedWidth"] - width) <= 2, geometry
        assert 0 <= geometry["note"][0] < geometry["note"][1] <= geometry["size"][0], geometry
        assert geometry["note"][2] <= geometry["size"][1], geometry
        print(f"MULTIPANEL_GEOMETRY width={width} {geometry}")
    page.evaluate("""async () => {
        const {Plotly} = await import('nicegui-plotly');
        const el = document.getElementById('multi-panel-test');
        el.style.width = '800px';
        await Plotly.Plots.resize(el);
    }""")
    page.locator("#multi-panel-test").screenshot(path=str(tmp_path / "chart-multipanel.png"))
    page.evaluate("document.getElementById('multi-panel-test').remove()")


def test_browser_micro_two_seeds_all_algorithms(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env.pop("NICEGUI_USER_SIMULATION", None)
    env.update({
        "TEMP": str(tmp_path), "TMP": str(tmp_path), "USERPROFILE": str(tmp_path),
        "APPDATA": str(tmp_path), "LOCALAPPDATA": str(tmp_path),
        "PYTHONDONTWRITEBYTECODE": "1", "WAPOPT_STOP_TOKEN": secrets.token_hex(24),
    })
    script = """
import os
import wapopt_gui.app as app
@app.nicegui_app.post("/__test_stop_" + os.environ["WAPOPT_STOP_TOKEN"])
def stop():
    app.nicegui_app.shutdown()
    return {}
run = app.ui.run
app.ui.run = lambda **kwargs: run(show=False, **kwargs)
app.main()
"""
    server = subprocess.Popen(
        [sys.executable, "-c", script, "--workspace", str(workspace), "--port", str(port)],
        cwd=workspace, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        def ready():
            if server.poll() is not None:
                raise AssertionError(f"server exited with {server.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return True
            except OSError:
                return False

        wait_for(ready, timeout=30)
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.environ["WAPOPT_TEST_BROWSER"], headless=True,
                args=["--disable-background-networking", "--no-proxy-server"])
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.set_default_timeout(30000)
                page.route("**/*", lambda route: (
                    route.continue_() if route.request.url.startswith(base + "/")
                    else route.abort()))
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                response = page.goto(base + "/")
                assert response.status == 200
                page.get_by_text(texts.UI["micro"], exact=True).first.click()
                page.get_by_text("Użytkownicy: 16", exact=False).first.wait_for()
                page.get_by_text(texts.PAGES[3], exact=True).first.click()
                page.get_by_label(texts.UI["exp_name"], exact=True).fill("browser_micro")
                page.get_by_label(texts.UI["repetitions"], exact=True).fill("2")
                names = algorithm_names()
                assert set(names) == {"exact", "greedy", "hybrid"}
                for name in names:
                    checkbox = page.locator(".q-checkbox").filter(
                        has=page.get_by_text(name, exact=True))
                    if checkbox.get_attribute("aria-checked") != "true":
                        checkbox.click()
                    playwright.expect(checkbox).to_have_attribute("aria-checked", "true")
                page.get_by_role("button", name=texts.UI["start_experiment"],
                                 exact=True).click()
                page.get_by_text("Stan: zakończono", exact=True).wait_for(timeout=90000)
                page.screenshot(path=str(tmp_path / "progress.png"), full_page=True)
                page.get_by_role("button", name=texts.UI["show_results"], exact=True).click()
                page.get_by_text(texts.RESULTS["cards"], exact=True).wait_for()
                page.get_by_text(texts.RESULTS["failure"], exact=True).wait_for()
                page.get_by_text(texts.RESULTS["table"], exact=True).wait_for()
                page.get_by_text(texts.RESULTS["table"], exact=True).scroll_into_view_if_needed()
                rows_in_grid = page.locator(".nicegui-aggrid .ag-row[row-index]")
                try:
                    playwright.expect(rows_in_grid).to_have_count(6, timeout=30000)
                except AssertionError:
                    page.screenshot(path=str(tmp_path / "grid_failure.png"), full_page=True)
                    print(f"GRID_DIAGNOSTIC pageerrors={sorted(set(errors))}")
                    print(page.locator(".nicegui-aggrid").evaluate(
                        "(el) => el.outerHTML.slice(0, 20000)"))
                    raise
                rows_in_grid.first.locator(".ag-cell").first.click()
                page.get_by_text(texts.RESULTS["comparison"], exact=True).wait_for()
                playwright.expect(page.locator(".js-plotly-plot:visible")).to_have_count(5)
                page.screenshot(path=str(tmp_path / "results.png"), full_page=True)
                for width in (1440, 900, 640, 320):
                    check_chart_geometry(page, width)
                    page.locator(".js-plotly-plot:visible").first.screenshot(
                        path=str(tmp_path / f"chart-{width}.png"))

                page.set_viewport_size({"width": 1440, "height": 1000})
                check_multiple_panels(page, workspace, tmp_path)
                for _ in range(2):
                    page.get_by_text(texts.PAGES[4], exact=True).first.click()
                    page.get_by_text("Stan: zakończono", exact=True).wait_for()
                    page.wait_for_function("""() => {
                        const plot = document.querySelector('.js-plotly-plot');
                        return plot?.data?.[0]?.y?.length === 6;
                    }""")
                    page.get_by_text(texts.PAGES[5], exact=True).first.click()
                    page.get_by_text(texts.RESULTS["table"], exact=True).wait_for()
                    page.wait_for_timeout(1200)
                    assert not errors, sorted(set(errors))
            finally:
                browser.close()

        directories = list((workspace / "results" / "browser_micro").iterdir())
        assert len(directories) == 1
        directory = directories[0]
        status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
        assert status["status"] == "finished"
        assert status["completed_runs"] == status["total_runs"] == 6
        experiment = json.loads((directory / "experiment.json").read_text(encoding="utf-8"))
        assert experiment["seeds"]["count"] == 2
        assert experiment["base_scenario"]["area"] == {"width_m": 45, "height_m": 30}
        with (directory / "summary.csv").open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        assert len(rows) == len({row["run_id"] for row in rows}) == 6
        assert {row["algorithm"] for row in rows} == set(names)
        assert len(list((directory / "instances").glob("*.json"))) == 2
        assert len(list((directory / "runs").glob("*.json"))) == 6
        for row in rows:
            instance = load_instance(directory / "instances" / f"{row['instance_key']}.json")
            run = json.loads((directory / "runs" /
                              f"{row['instance_key']}-{row['algorithm']}.json").read_text(
                                  encoding="utf-8"))
            assert instance.instance_id == run["instance_id"] == row["instance_id"]
            report = validate_solution(instance, Solution(**run["solution"]))
            assert asdict(report) == run["validation"]
            assert report.valid and row["valid"] == "True"
        print(f"BROWSER_E2E workspace={workspace} results={directory}")
        print(f"BROWSER_E2E algorithms={names} valid_runs={len(rows)} screenshots={tmp_path}")
        assert not errors, sorted(set(errors))
    finally:
        if server.poll() is None:
            try:
                request = urllib.request.Request(
                    base + "/__test_stop_" + env["WAPOPT_STOP_TOKEN"], data=b"", method="POST")
                with opener.open(request, timeout=10):
                    pass
                server.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                parent = psutil.Process(server.pid)
                for child in reversed(parent.children(recursive=True)):
                    try:
                        child.terminate()
                    except psutil.NoSuchProcess:
                        pass
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=10)
