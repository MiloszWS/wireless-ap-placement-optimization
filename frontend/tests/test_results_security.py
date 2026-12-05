import asyncio
import csv
import io
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_results_screen import experiment
from wapopt_gui.results_screen import ResultsScreen
from wapopt_gui.services import results_view
from wapopt_gui.services.results_repository import ResultsRepository


def hardlink(target, link):
    link.parent.mkdir(parents=True, exist_ok=True)
    os.link(target, link)


def test_hardlinked_results_are_rejected_for_read_download_and_plots(tmp_path, monkeypatch):
    directory = tmp_path / "workspace" / "results" / "name" / "stamp"
    directory.mkdir(parents=True)
    secret = tmp_path / "secret.csv"
    secret.write_text("instance_id,algorithm,status\nsecret,greedy,feasible\n")
    hardlink(secret, directory / "summary.csv")
    repo = ResultsRepository(tmp_path / "workspace")
    result = repo.read(directory)
    assert not result.rows
    assert any("hard link" in error.lower() for error in result.errors)
    errors = []
    screen = ResultsScreen(SimpleNamespace(workspace=repo.workspace, error=errors.append))
    screen.result = result
    screen.download()
    assert errors and "hard link" in str(errors[0]).lower()
    with pytest.raises(ValueError, match="(?i)hard link"):
        results_view.prepare_summarize(repo, directory)
    (directory / "summary.csv").unlink()
    image = tmp_path / "secret.png"
    image.write_bytes(b"secret")
    hardlink(image, directory / "plots" / "image.png")
    with pytest.raises(ValueError, match="(?i)hard link"):
        results_view.pngs(repo, directory)
    with pytest.raises(ValueError, match="(?i)hard link"):
        results_view.prepare_summarize(repo, directory)
    assert repo._inside(directory, repo.results_dir) == directory


@pytest.mark.parametrize("name", [
    "experiment.json", "status.json", "conditions.json",
    "runs/item.json", "instances/item.json",
])
def test_hardlinked_json_artifacts_are_not_read(tmp_path, name):
    directory = tmp_path / "workspace" / "results" / "name" / "stamp"
    directory.mkdir(parents=True)
    secret = tmp_path / "secret.json"
    secret.write_text('{"status":"finished","secret":"outside"}')
    hardlink(secret, directory / name)
    repo = ResultsRepository(tmp_path / "workspace")
    result = repo.read(directory)
    assert any("hard link" in error.lower() for error in result.errors)
    assert result.experiment is None and result.status is None
    assert not result.runs and not result.instances
    with pytest.raises(ValueError, match="(?i)hard link"):
        results_view.prepare_summarize(repo, directory)


def test_foreign_and_extra_files_are_never_deleted(tmp_path):
    async def scenario():
        repo = ResultsRepository(tmp_path)
        foreign = tmp_path / "results" / "foreign" / "stamp"
        foreign.mkdir(parents=True)
        (foreign / "status.json").write_text('{"status":"finished"}')
        (foreign / "notes.txt").write_text("keep")
        with pytest.raises(ValueError):
            repo.delete(foreign)
        assert (foreign / "notes.txt").read_text() == "keep"
        assert repo.list_experiments()[0].deletion_error
        directory = Path(await experiment(tmp_path))
        (directory.parent / "status.json").write_text('{"status":"finished"}')
        history = repo.list_experiments()
        assert any(item.path == directory and not item.deletion_error for item in history)
        (directory / "notes.txt").write_text("keep")
        with pytest.raises(ValueError):
            repo.delete(directory)
        assert (directory / "notes.txt").read_text() == "keep"
        (directory / "notes.txt").unlink()
        (directory / "runs" / "notes.txt").write_text("keep")
        with pytest.raises(ValueError):
            repo.delete(directory)
        assert (directory / "runs" / "notes.txt").read_text() == "keep"
        (directory / "runs" / "notes.txt").unlink()
        manifest = directory / "manifest.json"
        original = manifest.read_text(encoding="utf-8")
        manifest.write_text('{"identity":"' + "a" * 64 + '"}', encoding="utf-8")
        with pytest.raises(ValueError):
            repo.delete(directory)
        manifest.write_text(original, encoding="utf-8")
        run = next((directory / "runs").glob("*.json"))
        original_run = run.read_text(encoding="utf-8")
        run.write_text('{"instance_id":"foreign","algorithm":"greedy","status":"feasible"}',
                       encoding="utf-8")
        with pytest.raises(ValueError):
            repo.delete(directory)
        assert run.exists()
        run.write_text(original_run, encoding="utf-8")
        secret = tmp_path / "outside.txt"
        secret.write_text("keep")
        hardlink(secret, directory / "plots" / "other.png")
        with pytest.raises(ValueError, match="(?i)hard link"):
            repo.delete(directory)
        (directory / "plots" / "other.png").unlink()
        (directory / "plots").rmdir()
        for _ in range(2):
            code, output = await results_view.summarize(repo, directory)
            assert code == 0, output
        assert len(list((directory / "plots").rglob("*.png"))) == 10
        repo.delete(directory)
        assert not directory.exists()

    asyncio.run(scenario())


def test_new_files_are_not_swept_up_during_delete(tmp_path, monkeypatch):
    async def scenario():
        directory = Path(await experiment(tmp_path))
        repo = ResultsRepository(tmp_path)
        verify = repo._verify_deletion

        def inject(path):
            snapshot = verify(path)
            (directory / "new-user-data.txt").write_text("keep")
            return snapshot

        monkeypatch.setattr(repo, "_verify_deletion", inject)
        with pytest.raises(OSError):
            repo.delete(directory)
        assert (directory / "new-user-data.txt").read_text() == "keep"

    asyncio.run(scenario())


def test_default_csv_neutralizes_formulas_including_headers(tmp_path, monkeypatch):
    directory = tmp_path / "results" / "name" / "stamp"
    directory.mkdir(parents=True)
    (directory / "summary.csv").write_text(
        'instance_id,algorithm,status,=header\n=cmd,+calc,@formula,-danger\n',
        encoding="utf-8",
    )
    screen = ResultsScreen(SimpleNamespace(workspace=tmp_path, error=lambda e: pytest.fail(str(e))))
    screen.result = ResultsRepository(tmp_path).read(directory)
    downloads = []
    monkeypatch.setattr("wapopt_gui.results_screen.ui.download",
                        lambda data, **kw: downloads.append((data, kw)))
    screen.download()
    data, options = downloads[0]
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    assert rows == [["instance_id", "algorithm", "status", "'=header"],
                    ["'=cmd", "'+calc", "'@formula", "'-danger"]]
    assert options["filename"] == "summary_spreadsheet.csv"
    screen.download(raw=True)
    assert downloads[1][0] == (directory / "summary.csv").read_bytes()
    assert downloads[1][1]["filename"] == "summary.csv"


def test_summarize_ignores_hostile_cwd_and_pythonpath(tmp_path, monkeypatch):
    async def scenario():
        workspace = tmp_path / "workspace ; --out &"
        workspace.mkdir()
        directory = Path(await experiment(workspace))
        hostile = tmp_path / "hostile"
        package = hostile / "wapopt"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        marker = tmp_path / "executed"
        (package / "cli.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
        hostile_cwd = tmp_path / "hostile_cwd"
        cwd_package = hostile_cwd / "wapopt"
        cwd_package.mkdir(parents=True)
        (cwd_package / "__init__.py").write_text("")
        cwd_marker = tmp_path / "cwd_executed"
        (cwd_package / "cli.py").write_text(
            f"from pathlib import Path\nPath({str(cwd_marker)!r}).touch()\n")
        monkeypatch.chdir(hostile_cwd)
        monkeypatch.setenv("PYTHONPATH", str(hostile))
        monkeypatch.setenv("PYTHONHOME", str(hostile))
        code, output = await results_view.summarize(ResultsRepository(workspace), directory)
        assert code == 0, output
        assert not marker.exists() and not cwd_marker.exists()
        assert len(list((directory / "plots").rglob("*.png"))) == 5

    asyncio.run(scenario())
