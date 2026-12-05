import json
import os
import subprocess
from pathlib import Path

import pytest

from wapopt_gui.services.results_repository import ResultsRepository


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_full_partial_old_and_corrupt_are_isolated(tmp_path):
    root = tmp_path / "results"
    full = root / "full" / "stamp"
    write(full / "experiment.json", '{"name":"full"}')
    write(full / "status.json", '{"status":"finished","completed_runs":1}')
    write(full / "summary.csv", "instance_id,algorithm,status\nid,greedy,feasible\n")
    write(full / "runs" / "r.json",
          '{"instance_id":"id","algorithm":"greedy","status":"feasible"}')
    write(full / "instances" / "i.json",
          '{"instance_id":"id","area":{},"users":[],"candidates":[]}')
    partial = root / "partial" / "stamp"
    write(partial / "experiment.json", '{"name":"partial"}')
    write(partial / "status.json", '{"status":"running"}')
    write(partial / "summary.csv", "instance_id,algorithm,status\nid,greedy,feasible\n")
    old = root / "old" / "stamp"
    write(old / "experiment.json", '{"name":"old"}')
    write(old / "summary.csv", "instance_id,algorithm,status\n")
    broken = root / "broken" / "stamp"
    write(broken / "experiment.json", "{")
    write(broken / "status.json", '{"status":"wrong"}')
    write(broken / "summary.csv", "instance_id,algorithm,status\nid,greedy,ok\nbad\n")
    write(broken / "runs" / "bad.json", "NaN")
    write(broken / "instances" / "missing.json", "{}")
    repo = ResultsRepository(tmp_path)
    results = {r.path: r for r in repo.list_experiments()}
    assert set(results) == {full, partial, old, broken}
    assert not results[full].errors and not results[full].partial
    assert len(results[full].rows) == len(results[full].runs) == len(results[full].instances) == 1
    assert results[partial].partial and not results[partial].errors
    assert results[old].partial and not results[old].errors
    assert results[broken].partial and len(results[broken].rows) == 1
    assert len(results[broken].errors) == 5
    assert all(str(broken) in error for error in results[broken].errors)


def test_missing_partial_files_and_invalid_directories(tmp_path):
    directory = tmp_path / "results" / "name" / "stamp"
    write(directory / "status.json", '{"status":"running"}')
    write(directory / "runs", "not a directory")
    result = ResultsRepository(tmp_path).read(directory)
    assert result.partial and len(result.errors) == 3


def symlink_or_skip(link: Path, target: Path, *, directory: bool = True):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f"Cannot create symbolic links: {exc}")


def test_traversal_and_symlinks_are_rejected(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    outside.mkdir()
    inside = workspace / "results" / "name" / "stamp"
    inside.mkdir(parents=True)
    repo = ResultsRepository(workspace)
    for path in (outside, Path("../../outside"), workspace / "results"):
        with pytest.raises(ValueError):
            repo.delete(path)
    with pytest.raises(ValueError):
        repo.delete(inside)
    assert inside.exists() and outside.exists()


def test_directory_symlink_is_rejected(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "results").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = ResultsRepository(workspace)
    symlink_or_skip(workspace / "results" / "link", outside)
    with pytest.raises(ValueError):
        repo.delete(workspace / "results" / "link")
    with pytest.raises(ValueError):
        repo.read(workspace / "results" / "link")
    assert any("symbolic" in error for result in repo.list_experiments()
               for error in result.errors)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
def test_windows_junction_is_rejected(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "results").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = workspace / "results" / "junction"
    command = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                             capture_output=True, text=True, check=False)
    if command.returncode:
        pytest.skip(f"Cannot create junction: {command.stderr}")
    repo = ResultsRepository(workspace)
    with pytest.raises(ValueError):
        repo.delete(link)
    with pytest.raises(ValueError):
        repo.read(link)
    assert repo.list_experiments()[0].errors
    assert outside.exists()


def test_symlinked_artifacts_and_results_root(tmp_path):
    workspace = tmp_path / "workspace"
    directory = workspace / "results" / "name" / "stamp"
    directory.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"secret": 1}), encoding="utf-8")
    symlink_or_skip(directory / "experiment.json", outside, directory=False)
    result = ResultsRepository(workspace).read(directory)
    assert result.experiment is None and result.errors
    other_workspace = tmp_path / "other"
    other_workspace.mkdir()
    symlink_or_skip(other_workspace / "results", directory)
    with pytest.raises(ValueError):
        ResultsRepository(other_workspace).list_experiments()


def test_import_csv_reads_outside_but_never_writes_outside(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source.csv"
    source.write_text("id,x_m,y_m\nx,1,1\n", encoding="utf-8")
    repo = ResultsRepository(workspace)
    copied = repo.import_csv(source, Path("data/imports/source.csv"))
    assert copied.read_bytes() == source.read_bytes()
    with pytest.raises(FileExistsError):
        repo.import_csv(source, copied)
    with pytest.raises(ValueError):
        repo.import_csv(source, Path("../escape.csv"))
    symlink_or_skip(workspace / "link", tmp_path)
    with pytest.raises(ValueError):
        repo.import_csv(source, Path("link/escape.csv"))
    assert not (tmp_path / "escape.csv").exists()
