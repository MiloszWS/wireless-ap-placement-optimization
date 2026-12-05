"""Safe artifact access and grouping for the results view."""

from __future__ import annotations

import asyncio
import copy
import csv
import hashlib
import io
import json
import os
import sys
import uuid
from pathlib import Path

from wapopt_gui import texts
from wapopt_gui.services import backend_api
from wapopt_gui.services.job_runner import _trusted_cwd, _worker_environment
from wapopt_gui.services.results_repository import ExperimentResults, ResultsRepository


def condition_groups(result: ExperimentResults, repo: ResultsRepository) -> dict[str, list]:
    """Keep distinct base configurations and candidate sources apart."""
    experiment = result.experiment or {}
    sweep = experiment.get("sweep", {})
    if not isinstance(sweep, dict):
        return {}
    try:
        directory = repo._inside(result.path, repo.results_dir)
        path = repo._inside(directory / "conditions.json", directory)
        sources = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(sources, dict):
            return {}
    except (OSError, UnicodeError, ValueError, RecursionError):
        return {}
    groups: dict[str, list] = {}
    for row in result.rows:
        key = row.get("instance_key", "")
        instance = result.instances.get(f"{key}.json")
        if not instance or key not in sources:
            continue
        try:
            config = copy.deepcopy(instance["metadata"]["config"])
            if not isinstance(config, dict):
                continue
            metadata = instance["metadata"]
            if (row.get("instance_id") != instance["instance_id"]
                    or row.get("scenario") != str(metadata["scenario"])
                    or row.get("seed") != str(metadata["seed"])
                    or row.get("n") != str(len(instance["users"]))
                    or row.get("m") != str(len(instance["candidates"]))
                    or row.get("distribution") != config["users"]["distribution"]["mode"]):
                continue
            source = sources[key]
            placement = config["candidates"]["placement"]["mode"]
            if source is not None and (not isinstance(source, str) or len(source) != 64
                                       or any(c not in "0123456789abcdef" for c in source)):
                continue
            if (placement == "file") != (source is not None):
                continue
            config.pop("seed", None)
            for field in sweep:
                parts = field.split(".")
                parent = config
                for part in parts[:-1]:
                    parent = parent[int(part)] if isinstance(parent, list) else parent[part]
                if isinstance(parent, list):
                    parent[int(parts[-1])] = None
                else:
                    parent.pop(parts[-1], None)
            raw = json.dumps([config, source], sort_keys=True, ensure_ascii=False,
                             allow_nan=False)
            group = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            groups.setdefault(group, []).append(row)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            continue
    return groups


def artifacts(repo: ResultsRepository, directory: Path) -> list[Path]:
    directory = repo._inside(directory, repo.results_dir)
    paths = []
    for name in ("experiment.json", "status.json", "summary.csv", "summary_spreadsheet.csv",
                 "runs", "instances",
                 "plots", "environment.json", "conditions.json"):
        path = directory / name
        safe = repo._inside(path, directory)
        if safe.exists():
            paths.append(safe)
    return paths


def pngs(repo: ResultsRepository, directory: Path) -> list[tuple[Path, bytes]]:
    root = repo._inside(directory, repo.results_dir)
    plots = repo._inside(root / "plots", root)
    if not plots.is_dir():
        return []
    images = []
    def fail(exc: OSError) -> None:
        raise exc

    for folder, dirs, files in os.walk(plots, followlinks=False, onerror=fail):
        for name in sorted(dirs):
            repo._inside(Path(folder) / name, plots)
        for name in sorted(files):
            if name.endswith(".png"):
                safe = repo._inside(Path(folder) / name, plots)
                if safe.is_file():
                    images.append((safe, safe.read_bytes()))
    return images


def download_csv(repo: ResultsRepository, directory: Path, *, raw: bool = False) -> bytes:
    directory = repo._inside(directory, repo.results_dir)
    path = repo._inside(directory / "summary.csv", directory)
    if raw:
        return path.read_bytes()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        width = None
        for row in reader:
            if width is None:
                width = len(row)
                if not width:
                    raise ValueError("CSV: brak nagłówka")
            elif len(row) != width:
                raise ValueError(f"CSV: niepełny wiersz {reader.line_num}")
            writer.writerow([backend_api.spreadsheet_value(value) for value in row])
        if width is None:
            raise ValueError("CSV: brak nagłówka")
    return output.getvalue().encode("utf-8-sig")


def prepare_summarize(repo: ResultsRepository, directory: Path) -> tuple[Path, Path, Path]:
    directory = repo._inside(directory, repo.results_dir)
    if not directory.is_dir():
        raise ValueError(texts.UI["results_unavailable"])
    def fail(exc: OSError) -> None:
        raise exc

    for folder, dirs, files in os.walk(directory, followlinks=False, onerror=fail):
        for name in dirs + files:
            repo._inside(Path(folder) / name, directory)
    plots = repo._inside(directory / "plots", directory)
    token = uuid.uuid4().hex
    try:
        plots.mkdir()
        out = plots
    except FileExistsError:
        if not plots.is_dir():
            raise
        out = repo._inside(plots / token, directory)
        out.mkdir()
    cache = repo._inside(repo.workspace / "data" / "gui_mpl" / token, repo.workspace)
    cache.mkdir(parents=True)
    repo._inside(cache, repo.workspace)
    return directory, out, cache


async def summarize(repo: ResultsRepository, directory: Path) -> tuple[int, str]:
    directory, out, cache = await asyncio.to_thread(prepare_summarize, repo, directory)
    env = dict(_worker_environment(), MPLCONFIGDIR=str(cache), MPLBACKEND="Agg",
               TEMP=str(cache), TMP=str(cache), TMPDIR=str(cache))
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-B", "-X", "utf8", "-m", "wapopt.cli",
        "summarize", "--results", str(directory),
        "--out", str(out), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=_trusted_cwd(), env=env,
    )
    stdout, stderr = await process.communicate()
    return process.returncode, (stderr or stdout).decode("utf-8", errors="replace")
