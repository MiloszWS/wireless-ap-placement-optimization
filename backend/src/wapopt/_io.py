"""Safe artifact writes and input/output alias checks."""

import os
import tempfile
import time
from pathlib import Path
from typing import Callable, TextIO


def atomic_text_write(path: Path, write: Callable[[TextIO], None], *, newline=None) -> None:
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline=newline,
                                         dir=path.parent, prefix=f".{path.name}.",
                                         suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            write(stream)
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                break
            except PermissionError as exc:
                # Windows readers and security scanners can briefly lock the destination.
                if getattr(exc, "winerror", None) not in (5, 32) or attempt == 5:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def reject_alias(output: Path, inputs: list[Path]) -> None:
    output = Path(output)
    for source in inputs:
        source = Path(source)
        if output.resolve() == source.resolve() or (
                output.exists() and source.exists() and os.path.samefile(output, source)):
            raise ValueError(f"Output {output} aliases input {source}")
