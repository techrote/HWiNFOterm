"""Build a deterministic Python-required portable archive using only the stdlib.

Run from any directory: ``python /path/to/scripts/build_portable.py``. The ZIP
contains the application, Windows and Python launchers, user instructions and a
SHA-256 manifest. It contains neither Python nor HWiNFO, and never reads settings
or recordings. ZIP_STORED intentionally avoids zlib-version-dependent output.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STAMP = (1980, 1, 1, 0, 0, 0)
PYZ_MAIN = b'''import sys
if sys.version_info < (3, 11):
    print("HWiNFOterm needs Python 3.11 or newer.", file=sys.stderr)
    raise SystemExit(2)
from hwinfo_term.cli import main
raise SystemExit(main())
'''
PORTABLE_README = """HWiNFOterm {version} - portable application

REQUIREMENTS
Python 3.11 or newer is required. Python and HWiNFO are not included.
No pip install, administrator access, or internet connection is required.
Live monitoring requires Windows, HWiNFO's Sensors window and Shared Memory Support.
Use Windows Terminal for the interactive dashboard.

START
Extract this entire ZIP before launching. In PowerShell in the extracted folder:
  .\\Start-HWiNFOterm.cmd
  .\\Start-HWiNFOterm.cmd --demo
  .\\Start-HWiNFOterm.cmd --demo --once --json
  .\\Start-HWiNFOterm.cmd --doctor
  .\\Start-HWiNFOterm.cmd --help

On any platform with Python 3.11 or newer:
  python hwinfo-term.py --demo
  python hwinfo-term.pyz --demo --once --json

The demo is explicitly synthetic and keeps its default settings separately from
live monitoring. Existing HWiNFOterm settings are preserved across app upgrades.
Relative file paths are resolved against the directory you launch from.

RECORD AND REVIEW
  .\\Start-HWiNFOterm.cmd --record captures/session.jsonl --duration 300 --max-size-mib 256
  .\\Start-HWiNFOterm.cmd --replay captures/session.jsonl --summary --json
  .\\Start-HWiNFOterm.cmd --replay captures/session.jsonl --speed 4
  .\\Start-HWiNFOterm.cmd --replay captures/session.jsonl --export-csv captures/session.csv

Recordings and exports require new destination files. Add --demo when recording
synthetic data without HWiNFO. The optional size budget is an upper bound: capture
stops before an entire next record would exceed it, keeping a valid end marker.
Replay always identifies historical data and never
evaluates live threshold watches. MONITORING-GUIDE.md contains the complete user
guide, keyboard controls, filtering examples, source-quality rules and limits.

PROVENANCE
manifest.json records the source revision, working-tree state, included files
and their SHA-256 hashes. Clean builds compare the complete Python module list
and normalized build inputs with that revision, including ignored files and
changes hidden by Git index hints. A dirty source build is identified explicitly.
The ZIP name includes the source revision when available; SHA256SUMS.txt accompanies the
ZIP for checking the downloaded archive. Automated qualification is distinct
from acceptance against your live HWiNFO installation.

SOURCE AND HELP
https://github.com/techrote/HWiNFOterm
"""


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode("ascii")


def _git(root: Path, *arguments: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *arguments], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15, check=True,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return None
    return result.stdout.strip()


def _source_identity(root: Path) -> dict[str, object]:
    commit = _git(root, "rev-parse", "--verify", "HEAD")
    if not commit:
        return {"commit": None, "tree": None, "dirty": None}
    tree = _git(root, "rev-parse", f"{commit}^{{tree}}")
    status = _git(root, "status", "--porcelain", "--untracked-files=normal")
    return {"commit": commit, "tree": tree, "dirty": bool(status) if status is not None else None}


def _normalized_text(content: bytes) -> bytes:
    return content.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def _inputs_match_commit(root: Path, commit: str, inputs: dict[str, bytes]) -> bool:
    """Check captured payload inputs, including files Git status can conceal.

    Ignored Python files are still discovered by rglob, and assume-unchanged or
    skip-worktree index flags can hide edits/deletions. Compare both the package
    inventory and the exact normalized input bytes with the selected commit.
    These are the same captured bytes used to construct the archive below.
    """
    try:
        inventory = subprocess.run(
            ["git", "-C", str(root), "ls-tree", "-r", "-z", "--name-only", commit, "--", "src/hwinfo_term"],
            capture_output=True, timeout=15, check=True,
        ).stdout
        committed_modules = {
            path for path in inventory.decode("utf-8").split("\0")
            if path.endswith(".py") and "__pycache__" not in path.split("/")
        }
        included_modules = {path for path in inputs if path.startswith("src/hwinfo_term/") and path.endswith(".py")}
        if committed_modules != included_modules:
            return False
        for relative, content in inputs.items():
            committed = subprocess.run(
                ["git", "-C", str(root), "show", f"{commit}:./{relative}"],
                capture_output=True, timeout=15, check=True,
            ).stdout
            if _normalized_text(committed) != content:
                return False
    except (FileNotFoundError, subprocess.SubprocessError, UnicodeError):
        return False
    return True


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name, STAMP)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_STORED
            archive.writestr(info, data)
    return target.getvalue()


def _write_atomic(path: Path, content: bytes) -> None:
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, delete=False) as output:
            temporary = output.name
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def build(root: Path, output_dir: Path, *, require_clean: bool = False) -> dict[str, Path]:
    root = root.resolve()
    inputs: dict[str, bytes] = {}

    def capture(relative: str) -> bytes:
        content = _normalized_text((root / relative).read_bytes())
        inputs[relative] = content
        return content

    project = tomllib.loads(capture("pyproject.toml").decode("utf-8"))["project"]
    version = project["version"]
    if not isinstance(version, str) or not re.fullmatch(r"[0-9][A-Za-z0-9.+-]*", version):
        raise ValueError("Project version cannot be used as a portable filename")
    source = _source_identity(root)
    if require_clean and (source["commit"] is None or source["tree"] is None or source["dirty"] is not False):
        raise ValueError("A clean Git checkout is required for this build")
    capture("scripts/build_portable.py")

    package_root = root / "src" / "hwinfo_term"
    modules = {"__main__.py": PYZ_MAIN}
    for path in sorted(package_root.rglob("*.py")):
        if path.is_symlink():
            raise ValueError(f"Refusing a symlink in the application package: {path.name}")
        if "__pycache__" not in path.parts:
            modules[path.relative_to(package_root.parent).as_posix()] = capture(path.relative_to(root).as_posix())
    if "hwinfo_term/cli.py" not in modules:
        raise ValueError("The application package is missing cli.py")
    pyz = b"#!/usr/bin/env python3\n" + _zip_bytes(modules)
    files = {
        "hwinfo-term.pyz": pyz,
        "hwinfo-term.py": capture("hwinfo-term.py"),
        "Start-HWiNFOterm.cmd": capture("Start-HWiNFOterm.cmd").replace(b"\n", b"\r\n"),
        "README-PORTABLE.txt": PORTABLE_README.format(version=version).encode("utf-8"),
        "MONITORING-GUIDE.md": capture("docs/monitoring-guide.md"),
    }
    if source["commit"] and not _inputs_match_commit(root, str(source["commit"]), inputs):
        source["dirty"] = True
        if require_clean:
            raise ValueError("A clean Git checkout is required: portable build inputs differ from the selected commit")
    manifest = {
        "schema_version": 1,
        "application": "HWiNFOterm",
        "version": version,
        "python_requires": project["requires-python"],
        "bundled_python": False,
        "bundled_hwinfo": False,
        "source": source,
        "normalization": "LF for Python and text; CRLF for Windows launcher",
        "files": {
            name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            for name, data in sorted(files.items())
        },
        "modules": {
            name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            for name, data in sorted(modules.items())
        },
    }
    manifest_data = _json_bytes(manifest)
    files["manifest.json"] = manifest_data
    revision = str(source["commit"])[:12] if source["commit"] else "source"
    if source["dirty"]:
        revision += "-dirty"
    stem = f"HWiNFOterm-{version}-{revision}-portable"
    filename = stem + ".zip"
    archive = _zip_bytes(files)
    checksums = (f"{hashlib.sha256(archive).hexdigest()}  {filename}\n").encode("ascii")
    output_dir.mkdir(parents=True, exist_ok=True)
    outputs = {
        "archive": output_dir / filename,
        "manifest": output_dir / (stem + "-manifest.json"),
        "checksums": output_dir / (stem + "-SHA256SUMS.txt"),
    }
    for key, data in (("archive", archive), ("manifest", manifest_data), ("checksums", checksums)):
        _write_atomic(outputs[key], data)
    return outputs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist", help="artifact output directory")
    parser.add_argument("--require-clean", action="store_true", help="reject unknown or modified source revisions")
    args = parser.parse_args(argv)
    try:
        result = build(ROOT, args.output_dir, require_clean=args.require_clean)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"Portable build failed: {exc}\n")
    for path in result.values():
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
