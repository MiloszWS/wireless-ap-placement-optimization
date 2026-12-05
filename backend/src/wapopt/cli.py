"""Command-line interface for generation, solving and experiments."""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from dataclasses import asdict
from pathlib import Path

from wapopt._io import reject_alias
from wapopt.algorithms import ALGORITHMS
from wapopt.config import ConfigError, _json_load, load_config
from wapopt.experiments import run_experiment, solution_from_run, solve_checked
from wapopt.feasibility import feasibility_precheck
from wapopt.generator import generate_instance
from wapopt.instance import load_instance, save_instance
from wapopt.solution import AlgorithmParams, save_run_result
from wapopt.validation import validate_solution


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wapopt", allow_abbrev=False)
    parser.add_argument("--debug", action="store_true", help="Show error tracebacks")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, help_text: str):
        sub = commands.add_parser(name, help=help_text, description=help_text,
                                  allow_abbrev=False)
        sub.add_argument("--debug", action="store_true", default=argparse.SUPPRESS,
                         help="Show error tracebacks")
        return sub

    generate = command("generate", "Generate and save an instance")
    generate.add_argument("--config", type=Path, required=True)
    generate.add_argument("--seed", type=int)
    generate.add_argument("--set", action="append", default=[], metavar="PATH=JSON")
    generate.add_argument("--out", type=Path, required=True)
    check = command("check", "Check necessary feasibility conditions")
    check.add_argument("--instance", type=Path, required=True)
    solve = command("solve", "Solve and independently validate an instance")
    solve.add_argument("--instance", type=Path, required=True)
    solve.add_argument("--algorithm", choices=sorted(ALGORITHMS), required=True)
    solve.add_argument("--time-limit", type=float)
    solve.add_argument("--param", action="append", default=[], metavar="NAME=VALUE")
    solve.add_argument("--out", type=Path, required=True)
    validate = command("validate", "Independently validate a solution")
    validate.add_argument("--instance", type=Path, required=True)
    validate.add_argument("--solution", type=Path, required=True)
    plot = command("plot", "Plot an instance and optional valid solution")
    plot.add_argument("--instance", type=Path, required=True)
    plot.add_argument("--solution", type=Path)
    plot.add_argument("--out", type=Path, required=True)
    experiment = command("experiment", "Run or resume an experiment")
    experiment.add_argument("--config", type=Path, required=True)
    experiment.add_argument("--out", type=Path, default=Path("results"))
    resume = experiment.add_mutually_exclusive_group()
    resume.add_argument("--resume", action="store_true")
    resume.add_argument("--resume-dir", type=Path)
    experiment.add_argument("--progress", choices=["jsonl"])
    summarize = command("summarize", "Plot experiment summary statistics")
    summarize.add_argument("--results", type=Path, required=True)
    summarize.add_argument("--out", type=Path)
    return parser


def _params(items: list[str], time_limit: float | None) -> AlgorithmParams:
    values = {}
    for item in items:
        name, sep, raw = item.partition("=")
        if not sep or not name or not raw or name in values:
            raise ValueError(f"Invalid or duplicate parameter: {item}")
        try:
            value = _json_load(raw, name)
        except ConfigError:
            if name == "criterion" and raw in ("users", "demand"):
                value = raw
            else:
                raise
        values[name] = value
    if time_limit is not None:
        if "time_limit_s" in values:
            raise ValueError("Specify the time limit only once")
        values["time_limit_s"] = time_limit
    try:
        return AlgorithmParams(**values)
    except TypeError as exc:
        raise ValueError(str(exc)) from exc


def _load_solution(path: Path, instance):
    data = _json_load(path.read_text(encoding="utf-8"), str(path))
    return solution_from_run(data, instance)


def _execute(args: argparse.Namespace, *, directory_ready=None) -> int:
    if args.command == "generate":
        overrides = list(args.set)
        if args.seed is not None:
            overrides.append(f"seed={args.seed}")
        config = load_config(args.config, overrides)
        inputs = [args.config]
        if config.candidates.placement.mode == "file":
            inputs.append(config.source_dir / config.candidates.placement.path)
        reject_alias(args.out, inputs)
        instance = generate_instance(config)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        save_instance(instance, args.out)
        print(instance.instance_id)
    elif args.command == "check":
        instance = load_instance(args.instance)
        print(json.dumps({"instance_id": instance.instance_id, "n": len(instance.users),
                          "m": len(instance.candidates),
                          "feasibility_precheck": feasibility_precheck(instance)}, indent=2))
    elif args.command == "solve":
        reject_alias(args.out, [args.instance])
        instance = load_instance(args.instance)
        result = solve_checked(instance, args.algorithm, _params(args.param, args.time_limit))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        save_run_result(result, args.out)
        print(json.dumps({"status": result.status, "cost": result.cost,
                          "valid": result.validation.valid, "runtime_s": result.runtime_s}))
        if result.status == "error":
            print(f"error: {result.stats.get('error', 'Algorithm failed')}", file=sys.stderr)
        return 1 if result.status == "error" else 0
    elif args.command == "validate":
        instance = load_instance(args.instance)
        report = validate_solution(instance, _load_solution(args.solution, instance))
        print(json.dumps(asdict(report), indent=2))
        return 0 if report.valid else 1
    elif args.command == "plot":
        reject_alias(args.out, [args.instance] + ([args.solution] if args.solution else []))
        import matplotlib
        matplotlib.use("Agg")
        from wapopt.plotting import plot_instance

        instance = load_instance(args.instance)
        solution = _load_solution(args.solution, instance) if args.solution else None
        if args.solution and solution is None:
            raise ValueError("Solution file contains no solution")
        figure = plot_instance(instance, solution)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        output_format = matplotlib.rcParams["savefig.format"] if not args.out.suffix else None
        figure.savefig(args.out, format=output_format)
        import matplotlib.pyplot as plt
        plt.close(figure)
    elif args.command == "experiment":
        def progress(event):
            print(json.dumps(event, ensure_ascii=False, allow_nan=False), flush=True)

        options = {}
        if directory_ready is not None:
            options["directory_ready"] = directory_ready
        summary = run_experiment(args.config, args.out, resume=args.resume,
                                 resume_dir=args.resume_dir, debug=args.debug,
                                 progress=progress if args.progress == "jsonl" else None,
                                 **options)
        if not args.progress:
            print(summary)
    else:
        import matplotlib
        matplotlib.use("Agg")
        from wapopt.plotting import summarize_results

        for path in summarize_results(args.results, args.out):
            print(path)
    return 0


def main(argv: list[str] | None = None, *, directory_ready=None) -> int:
    raw_args = sys.argv[1:] if argv is None else argv
    try:
        args = _parser().parse_args(raw_args)
    except SystemExit as exc:
        if (exc.code and "experiment" in raw_args
                and ("--progress=jsonl" in raw_args
                     or any(a == "--progress" and b == "jsonl"
                            for a, b in zip(raw_args, raw_args[1:])))):
            print(json.dumps({"event": "failed",
                              "message": "Invalid command-line arguments; see stderr"}),
                  flush=True)
        raise
    try:
        return _execute(args, directory_ready=directory_ready)
    except Exception as exc:
        if args.command == "experiment" and args.progress == "jsonl":
            print(json.dumps({"event": "failed", "message": str(exc)},
                             ensure_ascii=False), flush=True)
        if args.debug:
            traceback.print_exc()
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
