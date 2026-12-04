"""Wireless access point placement optimization."""

import hashlib
from pathlib import Path


def _code_fingerprint() -> str:
    """Fingerprint package source files, not necessarily the code in memory."""
    package = Path(__file__).parent
    digest = hashlib.sha256()
    for path in sorted(package.rglob("*.py")):
        digest.update(path.relative_to(package).as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


_INITIAL_CODE_FINGERPRINT = _code_fingerprint()
