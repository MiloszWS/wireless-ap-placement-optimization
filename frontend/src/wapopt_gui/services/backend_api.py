"""The frontend's boundary to the backend."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence

from wapopt.algorithms import ALGORITHMS
from wapopt.config import config_from_dict, load_config
from wapopt.experiments import (
    experiment_hash as experiment_hash,
    load_experiment as load_experiment,
    parse_experiment as parse_experiment,
    scenario_variants as scenario_variants,
    solution_from_run,
    solve_checked,
    spreadsheet_value as spreadsheet_value,
    validate_experiment as validate_experiment,
    validate_experiment_row as validate_experiment_row,
)
from wapopt.feasibility import feasibility_precheck
from wapopt.generator import generate_instance
from wapopt.generators.candidates import generate_candidates
from wapopt.instance import instance_from_dict, load_instance
from wapopt.rng import make_rng_streams
from wapopt.solution import AlgorithmParams
from wapopt.validation import validate_solution


def algorithm_names() -> tuple[str, ...]:
    return tuple(ALGORITHMS)


def run_experiment_cli(directory_ready, argv: list[str] | None = None) -> int:
    from wapopt.cli import main

    return main(argv, directory_ready=directory_ready)


def scenario_from_dict(
    data: dict[str, Any], *, source_dir: Path | None = None,
    overrides: Sequence[str] = (),
) -> dict[str, Any]:
    return config_from_dict(data, source_dir=source_dir, overrides=overrides).to_dict()


def load_scenario(path: Path) -> dict[str, Any]:
    return load_config(path).to_dict()


def candidate_count(data: dict[str, Any], *, source_dir: Path | None = None) -> int:
    config = config_from_dict(data, source_dir=source_dir)
    streams = make_rng_streams(config.seed)
    return len(generate_candidates(config.area, config.candidates, config.source_dir,
                                   streams.candidate_positions, streams.candidate_types))


def generate(data: dict[str, Any], *, source_dir: Path | None = None) -> dict[str, Any]:
    return generate_instance(config_from_dict(data, source_dir=source_dir)).to_dict()


def precheck(instance: dict[str, Any]) -> dict[str, Any]:
    return feasibility_precheck(instance_from_dict(instance))


def solve(
    instance: dict[str, Any], algorithm: str, params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return solve_checked(instance_from_dict(instance), algorithm,
                         AlgorithmParams(**(params or {}))).to_dict()


def read_instance(path: Path) -> dict[str, Any]:
    return load_instance(path).to_dict()


def normalize_instance(instance: dict[str, Any]) -> dict[str, Any]:
    return instance_from_dict(instance).to_dict()


def check_solution(instance: dict[str, Any], solution: dict[str, Any]) -> dict[str, Any] | None:
    parsed = solution_from_run(solution, instance_from_dict(instance))
    if parsed is None:
        return None
    return {"active": parsed.active, "assignment": parsed.assignment}


def solution_report(instance: dict[str, Any], solution: dict[str, Any]) -> dict[str, Any]:
    parsed_instance = instance_from_dict(instance)
    parsed_solution = solution_from_run(solution, parsed_instance)
    return vars(validate_solution(parsed_instance, parsed_solution)).copy()


def instance_json(instance: dict[str, Any]) -> str:
    return json.dumps(instance_from_dict(instance).to_dict(), ensure_ascii=False,
                      indent=2, allow_nan=False)


def solution_json(instance: dict[str, Any], solution: dict[str, Any]) -> str:
    return json.dumps(check_solution(instance, solution), ensure_ascii=False,
                      indent=2, allow_nan=False)
