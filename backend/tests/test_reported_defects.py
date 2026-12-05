import json
import os
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from wapopt.config import load_config
from wapopt.generator import generate_instance
from wapopt.instance import save_instance

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "configs" / "scenarios" / "micro_uniform.json"


@pytest.mark.parametrize(("mode", "hash_policy", "header", "stale_loaded"), [
    ("timestamp", "default", "matching", True),
    ("timestamp", "default", "mtime", False),
    ("timestamp", "default", "size", False),
    ("checked", "default", "matching", False),
    ("unchecked", "default", "matching", True),
    ("checked", "never", "matching", True),
    ("unchecked", "always", "matching", False),
    ("timestamp", "default", "flags", False),
    ("timestamp", "default", "magic", False),
])
def test_cache_validation_follows_python_import_rules(
        tmp_path, mode, hash_policy, header, stale_loaded):
    source = tmp_path / "src"
    shutil.copytree(ROOT / "src" / "wapopt", source / "wapopt",
                    ignore=shutil.ignore_patterns("__pycache__"))
    code = source / "wapopt" / "geometry.py"
    original = code.read_bytes()
    stat = code.stat()
    code.write_bytes(original.replace(b"TOLERANCE = 1e-9", b"TOLERANCE = 1e-6", 1))
    os.utime(code, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    modes = {"timestamp": py_compile.PycInvalidationMode.TIMESTAMP,
             "checked": py_compile.PycInvalidationMode.CHECKED_HASH,
             "unchecked": py_compile.PycInvalidationMode.UNCHECKED_HASH}
    cache = Path(py_compile.compile(str(code), doraise=True, invalidation_mode=modes[mode]))
    code.write_bytes(original + (b"\n" if header == "size" else b""))
    mtime = stat.st_mtime_ns + (2_000_000_000 if header == "mtime" else 0)
    os.utime(code, ns=(stat.st_atime_ns, mtime))
    if header in {"flags", "magic"}:
        contents = bytearray(cache.read_bytes())
        contents[4 if header == "flags" else 0] = 0xff
        cache.write_bytes(contents)
    before, cache_mtime = cache.read_bytes(), cache.stat().st_mtime_ns
    script = (
        "import wapopt.geometry\n"
        "from wapopt.experiments import _verify_code\n"
        f"assert wapopt.geometry.TOLERANCE == {1e-6 if stale_loaded else 1e-9!r}\n"
        "_verify_code()\n"
    )
    env = {**os.environ, "PYTHONPATH": str(source), "PYTHONDONTWRITEBYTECODE": "1"}
    process = subprocess.run([sys.executable, "--check-hash-based-pycs", hash_policy,
                              "-c", script], cwd=tmp_path, env=env,
                             text=True, capture_output=True)
    assert process.returncode == 0, process.stderr
    assert cache.read_bytes() == before
    assert cache.stat().st_mtime_ns == cache_mtime


def test_unloaded_stale_cache_is_not_rejected(tmp_path):
    source = tmp_path / "src"
    shutil.copytree(ROOT / "src" / "wapopt", source / "wapopt",
                    ignore=shutil.ignore_patterns("__pycache__"))
    code = source / "wapopt" / "plotting.py"
    cache = Path(py_compile.compile(str(code), doraise=True))
    original, stat = code.read_bytes(), code.stat()
    code.write_bytes(original.replace(b'"""', b"'''", 2))
    os.utime(code, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    before, cache_mtime = cache.read_bytes(), cache.stat().st_mtime_ns
    script = (
        "import sys\n"
        "from wapopt.experiments import _verify_code\n"
        "assert 'wapopt.plotting' not in sys.modules\n"
        "_verify_code()\n"
    )
    env = {**os.environ, "PYTHONPATH": str(source), "PYTHONDONTWRITEBYTECODE": "1"}
    process = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env,
                             text=True, capture_output=True)
    assert process.returncode == 0, process.stderr
    assert cache.read_bytes() == before
    assert cache.stat().st_mtime_ns == cache_mtime


@pytest.mark.parametrize("cache_action", ["delete", "replace"])
def test_cache_change_after_fresh_import_is_not_rejected(tmp_path, cache_action):
    source = tmp_path / "src"
    shutil.copytree(ROOT / "src" / "wapopt", source / "wapopt",
                    ignore=shutil.ignore_patterns("__pycache__"))
    code = source / "wapopt" / "geometry.py"
    py_compile.compile(str(code), doraise=True)
    script = (
        "import pathlib, wapopt.geometry\n"
        "cache = pathlib.Path(wapopt.geometry.__cached__)\n"
        f"if {cache_action!r} == 'delete':\n"
        "    cache.unlink()\n"
        "else:\n"
        "    cache.write_bytes(b'not a pyc')\n"
        "before = cache.read_bytes() if cache.exists() else None\n"
        "mtime = cache.stat().st_mtime_ns if cache.exists() else None\n"
        "from wapopt.experiments import _verify_code\n"
        "_verify_code()\n"
        "assert (cache.read_bytes() if cache.exists() else None) == before\n"
        "assert (cache.stat().st_mtime_ns if cache.exists() else None) == mtime\n"
    )
    env = {**os.environ, "PYTHONPATH": str(source), "PYTHONDONTWRITEBYTECODE": "1"}
    process = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env,
                             text=True, capture_output=True)
    assert process.returncode == 0, process.stderr


@pytest.mark.parametrize("debug", [False, True])
def test_cli_solve_reports_error_status(tmp_path, debug):
    instance, output = tmp_path / "instance.json", tmp_path / "result.json"
    save_instance(generate_instance(load_config(SCENARIO)), instance)
    args = [sys.executable, "-m", "wapopt.cli", "solve", "--instance", str(instance),
            "--algorithm", "exact",
            "--param", "max_candidates=5", "--out", str(output)]
    if debug:
        args.append("--debug")
    process = subprocess.run(args, cwd=tmp_path, text=True, capture_output=True)
    assert process.returncode == 1
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == json.loads(process.stdout)["status"] == "error"
    assert result["stats"]["error"] in process.stderr
    assert "max_candidates" in process.stderr
    assert "Traceback" not in process.stderr
