"""Safe artifact writes and input/output alias checks."""

import os
import tempfile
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
        os.replace(temporary, path)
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
