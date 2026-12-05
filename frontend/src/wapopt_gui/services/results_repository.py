"""Read experiment artifacts and manage files within a workspace."""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wapopt_gui.services import backend_api


@dataclass
class ExperimentResults:
    path: Path
    experiment: dict[str, Any] | None = None
    status: dict[str, Any] | None = None
    rows: list[dict[str, str]] = field(default_factory=list)
    runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    instances: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    deletion_error: str | None = None

    @property
    def partial(self) -> bool:
        return self.status is None or self.status.get("status") != "finished"


class ResultsRepository:
    def __init__(self, workspace: Path):
        self.workspace = Path(workspace).expanduser().resolve()

    def _inside(self, path: Path, root: Path, *, allow_root: bool = False) -> Path:
        root = root.resolve()
        if not root.is_relative_to(self.workspace):
            raise ValueError(f"Path outside workspace: {root}")
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root) or (resolved == root and not allow_root):
            raise ValueError(f"Path outside permitted directory: {candidate}")
        # Reject links even when their current target happens to be inside the root.
        current = candidate.absolute()
        while current != self.workspace and current != current.parent:
            if self._is_link(current):
                raise ValueError(f"Symbolic links are not allowed: {current}")
            current = current.parent
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                raise ValueError(f"Niedozwolone dowiązania twarde (Hard links): {candidate}")
        return resolved

    @staticmethod
    def _is_link(path: Path) -> bool:
        is_junction = getattr(path, "is_junction", lambda: False)
        try:
            attributes = getattr(path.lstat(), "st_file_attributes", 0)
        except FileNotFoundError:
            return False
        return (path.is_symlink() or is_junction()
                or bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)))

    @property
    def results_dir(self) -> Path:
        path = self.workspace / "results"
        if self._is_link(path) or not path.resolve().is_relative_to(self.workspace):
            raise ValueError("results: symbolic link or path outside workspace")
        return path.resolve()

    def list_experiments(self) -> list[ExperimentResults]:
        root = self.results_dir
        if not root.exists():
            return []
        found: list[ExperimentResults] = []

        def walk(directory: Path) -> None:
            try:
                children = list(directory.iterdir())
            except OSError as exc:
                found.append(ExperimentResults(directory, errors=[f"{directory}: {exc}"]))
                return
            markers = {"experiment.json", "status.json", "summary.csv", "runs", "instances"}
            depth = len(directory.relative_to(root).parts)
            present = {child.name for child in children}
            if directory != root and (
                bool(present & (markers - {"status.json"}))
                or (depth >= 2 and "status.json" in present)
            ):
                found.append(self.read(directory))
                return
            if depth >= 2 and not any(child.is_dir() for child in children):
                found.append(self.read(directory))
                return
            for child in sorted(children):
                try:
                    if self._is_link(child):
                        found.append(ExperimentResults(child, errors=[
                            f"{child}: symbolic links are not allowed"]))
                    elif child.is_dir():
                        walk(self._inside(child, root))
                except (OSError, ValueError) as exc:
                    found.append(ExperimentResults(child, errors=[f"{child}: {exc}"]))

        walk(root)
        for result in found:
            try:
                directory = self._inside(result.path, root)
                self._verify_deletion(directory)
            except (OSError, ValueError, UnicodeError, RecursionError) as exc:
                result.deletion_error = str(exc)
        return found

    def read(self, path: Path) -> ExperimentResults:
        directory = self._inside(path, self.results_dir)
        if not directory.is_dir():
            raise ValueError(f"Experiment directory does not exist: {directory}")
        result = ExperimentResults(directory)

        def read_json(path: Path) -> dict[str, Any] | None:
            try:
                safe = self._inside(path, directory)
                def invalid_constant(value: str) -> None:
                    raise ValueError(f"invalid JSON constant: {value}")

                value = json.loads(safe.read_text(encoding="utf-8"),
                                   parse_constant=invalid_constant)
                if not isinstance(value, dict):
                    raise ValueError("expected a JSON object")
                return value
            except (OSError, UnicodeError, ValueError, RecursionError) as exc:
                result.errors.append(f"{path}: {exc}")
                return None

        experiment = directory / "experiment.json"
        result.experiment = read_json(experiment)
        conditions = directory / "conditions.json"
        if conditions.exists() or conditions.is_symlink():
            try:
                self._inside(conditions, directory)
            except (OSError, ValueError) as exc:
                result.errors.append(f"{conditions}: {exc}")
        status = directory / "status.json"
        if status.exists() or status.is_symlink():
            result.status = read_json(status)
            if result.status is not None and (
                not isinstance(result.status.get("status"), str)
                or result.status["status"] not in {"running", "finished", "cancelled", "failed"}
            ):
                result.errors.append(f"{status}: invalid status")
                result.status = None
        summary = directory / "summary.csv"
        try:
            safe_summary = self._inside(summary, directory)
            with safe_summary.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream, strict=True)
                headers = reader.fieldnames
                if (not headers or len(headers) != len(set(headers))
                        or not {"instance_id", "algorithm", "status"} <= set(headers)):
                    raise ValueError("invalid summary headers")
                for row in reader:
                    if None in row or any(value is None for value in row.values()):
                        raise ValueError(f"incomplete row at line {reader.line_num}")
                    result.rows.append(row)
        except (OSError, UnicodeError, ValueError, csv.Error) as exc:
            result.errors.append(f"{summary}: {exc}")
        for folder, target, required in (
            ("runs", result.runs, {"instance_id", "algorithm", "status"}),
            ("instances", result.instances, {"instance_id", "area", "users", "candidates"}),
        ):
            path = directory / folder
            if not path.exists() and not path.is_symlink():
                continue
            try:
                safe_dir = self._inside(path, directory)
                if not safe_dir.is_dir():
                    raise ValueError("expected a directory")
                for file in sorted(safe_dir.glob("*.json")):
                    value = read_json(file)
                    if value is not None:
                        target[file.name] = value
                        missing = required - set(value)
                        if missing:
                            result.errors.append(f"{file}: missing keys: {sorted(missing)}")
            except (OSError, ValueError) as exc:
                result.errors.append(f"{path}: {exc}")
        return result

    def _verify_deletion(self, directory: Path) -> tuple[list[tuple[Path, os.stat_result]], list[Path]]:
        """Only delete an intact, identifiable experiment with known artifacts."""
        def fail(reason: str) -> None:
            raise ValueError(f"Nie można usunąć wyników: {reason}")

        parts = directory.relative_to(self.results_dir).parts
        if len(parts) != 2 or not re.fullmatch(r"\d{8}T\d{12}-[0-9a-f]{8}-.+", parts[1]):
            fail("nieznany układ lub nazwa folderu eksperymentu")
        result = self.read(directory)
        if result.errors or result.status is None or result.status.get("status") not in {
            "finished", "cancelled", "failed"
        }:
            fail("wyniki są uszkodzone, niekompletne lub eksperyment nadal trwa")

        def load(name: str) -> dict:
            path = self._inside(directory / name, directory)
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                fail(f"nieprawidłowy plik {name}")
            return data

        try:
            config = result.experiment
            if not isinstance(config, dict) or config.get("name") != parts[0]:
                fail("nazwa eksperymentu nie zgadza się z folderem")
            bases = config.get("base_scenarios", [config.get("base_scenario")])
            if not isinstance(bases, list) or not bases or not all(
                isinstance(base, dict) for base in bases
            ):
                fail("brak osadzonych scenariuszy")
            _, algorithms = backend_api.parse_experiment(config, source_dir=directory)
            normalized = [backend_api.config_from_dict(base, source_dir=directory).to_dict()
                          for base in bases]
            conditions = load("conditions.json")
            manifest = load("manifest.json")
            environment = load("environment.json")
            identity = manifest.get("identity")
            if (not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity)
                    or environment.get("identity") != identity
                    or not parts[1].startswith(parts[1][:22] + identity[:8] + "-")):
                fail("niezgodna tożsamość eksperymentu")
            if any(not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key)
                   or (value is not None and (not isinstance(value, str)
                       or not re.fullmatch(r"[0-9a-f]{64}", value)))
                   for key, value in conditions.items()):
                fail("nieprawidłowe warunki eksperymentu")
            expected = backend_api.experiment_hash({
                "format_version": 4, "experiment": config, "bases": normalized,
                "sources": sorted({v for v in conditions.values() if v is not None}),
                "conditions": conditions,
                "environment": {k: v for k, v in environment.items() if k != "identity"},
            })
            if identity != expected:
                fail("niezgodna tożsamość eksperymentu")
            parsed_instances = {}
            for name, data in result.instances.items():
                key = name.removesuffix(".json")
                if key not in conditions:
                    fail(f"nieznana instancja: {name}")
                parsed_instances[key] = backend_api.instance_from_dict(data)
            params_by_name = dict(algorithms)
            for name, data in result.runs.items():
                key, algorithm = name[:64], name[65:].removesuffix(".json")
                params = params_by_name.get(algorithm)
                if name[64:65] != "-" or key not in parsed_instances or params is None:
                    fail(f"nieznany przebieg: {name}")
                run_id = backend_api.experiment_hash(
                    {"instance_key": key, "algorithm": algorithm, "params": params.__dict__})
                stats = data.get("stats")
                if (data.get("algorithm") != algorithm or data.get("params") != params.__dict__
                        or data.get("time_limit_s") != params.time_limit_s
                        or not isinstance(stats, dict) or stats.get("run_id") != run_id
                        or stats.get("instance_key") != key):
                    fail(f"niezgodny przebieg: {name}")
                backend_api.validate_experiment_row(
                    config["name"], parsed_instances[key], data, key, run_id)
        except (OSError, UnicodeError, ValueError, TypeError, KeyError,
                ArithmeticError, RecursionError) as exc:
            raise ValueError(f"Nie można zweryfikować eksperymentu: {exc}") from exc

        root_files = {"experiment.json", "status.json", "summary.csv", "summary_spreadsheet.csv",
                      "environment.json", "manifest.json", "conditions.json", ".gui-process.json"}
        plot_files = {"cost_vs_n.png", "runtime_vs_n.png", "cost_vs_density.png",
                      "gap_vs_n.png", "failure_rate.png"}
        algorithm_names = {name for name, _ in algorithms}
        files: list[tuple[Path, os.stat_result]] = []
        directories: list[Path] = []

        def check(folder: Path, kind: str) -> None:
            for entry in folder.iterdir():
                safe = self._inside(entry, directory)
                if kind == "root" and entry.name in {"runs", "instances", "plots"}:
                    if not safe.is_dir():
                        fail(f"oczekiwano katalogu: {entry}")
                    check(safe, entry.name)
                    directories.append(safe)
                elif kind == "plots" and safe.is_dir() and re.fullmatch(r"[0-9a-f]{32}", entry.name):
                    check(safe, "plot_batch")
                    directories.append(safe)
                elif not safe.is_file():
                    fail(f"nieznany element: {entry}")
                elif kind == "root" and entry.name in root_files:
                    files.append((safe, safe.stat()))
                elif kind in {"plots", "plot_batch"} and entry.name in plot_files:
                    files.append((safe, safe.stat()))
                elif (kind == "instances" and entry.suffix == ".json"
                      and entry.stem in conditions):
                    files.append((safe, safe.stat()))
                elif (kind == "runs" and entry.suffix == ".json"
                      and entry.name[64:65] == "-" and entry.name[:64] in conditions
                      and entry.name[65:-5] in algorithm_names):
                    files.append((safe, safe.stat()))
                else:
                    fail(f"nieznany plik: {entry}")

        check(directory, "root")
        return files, directories

    def delete(self, path: Path) -> None:
        directory = self._inside(path, self.results_dir)
        if not directory.is_dir():
            raise ValueError(f"Experiment directory does not exist: {directory}")
        files, directories = self._verify_deletion(directory)
        for path, before in files:
            self._inside(path, directory)
            current = path.stat()
            if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
            ):
                raise ValueError(f"Plik zmienił się podczas usuwania: {path}")
            path.unlink()
        for folder in directories:
            self._inside(folder, directory).rmdir()
        directory.rmdir()

    def import_csv(self, source: Path, destination: Path) -> Path:
        """Copy an external CSV to a new file under the workspace."""
        source = Path(source).expanduser().resolve(strict=True)
        if source.suffix.lower() != ".csv" or not source.is_file():
            raise ValueError("source: expected a CSV file")
        target = self._inside(destination, self.workspace)
        if target.suffix.lower() != ".csv":
            raise ValueError("destination: expected a CSV file")
        target.parent.mkdir(parents=True, exist_ok=True)
        target = self._inside(destination, self.workspace)
        with source.open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        return target
