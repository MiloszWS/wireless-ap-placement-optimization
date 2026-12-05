"""Isolated CLI entry point; workspace is data, never an import directory."""

import argparse
import json
import os
import sys
from pathlib import Path

from wapopt_gui.services.backend_api import run_experiment_cli
from wapopt_gui.services.job_runner import record_launch, record_process


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("command", choices=("experiment", "solve"))
    args, remainder = parser.parse_known_args()
    if not args.workspace.is_absolute():
        parser.error("workspace must be absolute")
    callback = None
    if args.command == "experiment":
        record_launch(args.workspace, Path(os.environ["WAPOPT_GUI_LAUNCH_DIR"]))
        print(json.dumps({"event": "gui_ready", "launch_id": os.environ["WAPOPT_GUI_LAUNCH_ID"]}),
              flush=True)
        if sys.stdin.buffer.read(1) != b"1":
            return 1
        def callback(directory, started_at):
            record_process(args.workspace, directory, started_at)
    return run_experiment_cli(callback, [args.command, *remainder])


if __name__ == "__main__":
    raise SystemExit(main())
