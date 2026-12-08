"""Build a separate Windows x64 bundle with pinned, private CPython.

The application and all upstream runtime files remain byte-for-byte unchanged.
Use --runtime-zip for an offline build or explicitly request --download-runtime.
The existing small Python-required portable application is a separate input.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from build_portable import _json_bytes, _normalized_text, _write_atomic, _zip_bytes
from verify_portable import MAX_PACKAGE_BYTES, _archive_files, _check_hashes, inspect_archive


ROOT = Path(__file__).resolve().parents[1]
LOCK_PATH = Path(__file__).with_name("windows_runtime.json")
MAX_RUNTIME_DOWNLOAD = 32 * 1024 * 1024
LAUNCHER = b'''@echo off\r
setlocal EnableExtensions DisableDelayedExpansion\r
rem This bundle always uses its own interpreter. Preserve the caller's cwd.\r
if not exist "%~dp0runtime\\python.exe" goto incomplete\r
if not exist "%~dp0application\\hwinfo-term.py" goto incomplete\r
"%~dp0runtime\\python.exe" "%~dp0application\\hwinfo-term.py" %*\r
exit /b %errorlevel%\r
:incomplete\r
echo HWiNFOterm standalone files are missing. Extract the entire Windows bundle. 1>&2\r
exit /b 2\r
'''
README = """HWiNFOterm {version} - Windows x64 standalone application

START
Extract the entire ZIP into a folder and open that folder in Windows Terminal.
  .\\Start-HWiNFOterm.cmd
  .\\Start-HWiNFOterm.cmd --demo
  .\\Start-HWiNFOterm.cmd --doctor
  .\\Start-HWiNFOterm.cmd --demo --once --json

Python {python_version} is included privately in runtime/. No Python setup,
pip installation, administrator access or runtime download is required.
The launcher calls only that bundled interpreter. Keep runtime/, application/
and this launcher together. Relative capture/export paths use your current
directory, including when the launcher is called from another directory.

Live monitoring requires Windows 10 or newer on x64, HWiNFO's Sensors window
and Shared Memory Support. --demo is explicitly synthetic. HWiNFO is not bundled.

CAPTURE AND REVIEW
  .\\Start-HWiNFOterm.cmd --record captures/session.jsonl --duration 300 --max-size-mib 256
  .\\Start-HWiNFOterm.cmd --replay captures/session.jsonl --summary --json
  .\\Start-HWiNFOterm.cmd --replay captures/session.jsonl --speed 4
  .\\Start-HWiNFOterm.cmd --replay captures/session.jsonl --export-csv captures/session.csv

New destination files are required. application/MONITORING-GUIDE.md is the
complete offline guide. The application files in that directory are identical
to the separately qualified small Python-required portable application.

RUNTIME AND PROVENANCE
CPython comes from the official Windows embeddable distribution. Every upstream
file, including runtime/LICENSE.txt and its isolated module-search settings,
is preserved unchanged. manifest-standalone.json records the original source
commit, application archive digest, runtime URL/digest and every payload hash.
The companion checksum checks this Windows bundle itself. The runtime version
is fixed for this bundle; updates are delivered in a new qualified bundle.

Official runtime source: {runtime_url}
Official release/checksums: {source_page}
Project: https://github.com/techrote/HWiNFOterm
"""


def runtime_lock() -> dict[str, object]:
    lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    parsed = urllib.parse.urlsplit(lock["url"])
    if (lock.get("schema_version") != 1 or lock.get("implementation") != "CPython"
            or lock.get("architecture") != "amd64" or lock.get("platform") != "win32"
            or parsed.scheme != "https" or parsed.netloc != "www.python.org"
            or not parsed.path.startswith("/ftp/python/") or parsed.query or parsed.fragment
            or not re.fullmatch(r"[0-9a-f]{64}", lock.get("sha256", ""))):
        raise ValueError("Invalid official Windows runtime lock")
    if not isinstance(lock.get("files"), dict) or not {"python.exe", "LICENSE.txt"}.issubset(lock["files"]):
        raise ValueError("Runtime lock is missing the interpreter or license")
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in {".", ".."} for name in lock["files"]):
        raise ValueError("Runtime lock contains an unsafe filename")
    return lock


def runtime_metadata(lock: dict[str, object]) -> dict[str, object]:
    metadata = {name: lock[name] for name in ("implementation", "version", "architecture", "platform", "url", "source_page", "filename", "sha256", "bytes")}
    metadata["license"] = {"path": "runtime/LICENSE.txt", **lock["files"]["LICENSE.txt"]}
    return metadata


def read_runtime(path: Path, lock: dict[str, object]) -> dict[str, bytes]:
    if path.stat().st_size > MAX_RUNTIME_DOWNLOAD:
        raise ValueError("Runtime download exceeds the 32 MiB validation limit")
    contents = path.read_bytes()
    if len(contents) != lock["bytes"] or hashlib.sha256(contents).hexdigest() != lock["sha256"]:
        raise ValueError("Runtime ZIP differs from the pinned official CPython download")
    files = _archive_files(io.BytesIO(contents), expected=set(lock["files"]))
    _check_hashes(files, lock["files"])
    return files


def download_runtime(destination: Path, lock: dict[str, object]) -> Path:
    """Fetch only the pinned upstream URL and validate before publishing bytes."""
    with urllib.request.urlopen(lock["url"], timeout=30) as response:
        content = response.read(MAX_RUNTIME_DOWNLOAD + 1)
    if (len(content) > MAX_RUNTIME_DOWNLOAD or len(content) != lock["bytes"]
            or hashlib.sha256(content).hexdigest() != lock["sha256"]):
        raise ValueError("Downloaded runtime differs from the pinned official CPython archive")
    destination.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(destination, content)
    return destination


def build(application_archive: Path, runtime_archive: Path, output_dir: Path) -> dict[str, Path]:
    application, original = inspect_archive(application_archive)
    original_bytes = application_archive.read_bytes()
    if original_bytes != _zip_bytes(application):
        raise ValueError("Use an unmodified deterministic portable ZIP from build_portable.py")
    lock = runtime_lock()
    runtime = read_runtime(runtime_archive, lock)
    minimum = re.fullmatch(r">=(\d+)\.(\d+)", original.get("python_requires", ""))
    if not minimum or tuple(map(int, minimum.groups())) > tuple(map(int, lock["version"].split(".")[:2])):
        raise ValueError("The application's Python requirement is unsupported by this runtime")
    files = {"application/" + name: content for name, content in application.items()}
    files.update({"runtime/" + name: content for name, content in runtime.items()})
    files["Start-HWiNFOterm.cmd"] = LAUNCHER
    files["README-STANDALONE.txt"] = README.format(
        version=original["version"], python_version=lock["version"], runtime_url=lock["url"], source_page=lock["source_page"],
    ).encode("utf-8")
    if sum(map(len, files.values())) > MAX_PACKAGE_BYTES:
        raise ValueError("Standalone payload exceeds the 64 MiB validation limit")
    recipe = ("build_standalone.py", "build_portable.py", "verify_portable.py", "windows_runtime.json")
    manifest = {
        "schema_version": 1, "application": "HWiNFOterm", "distribution": "windows-standalone",
        "version": original["version"], "architecture": "amd64", "bundled_python": True, "bundled_hwinfo": False,
        "source": original["source"], "runtime": runtime_metadata(lock),
        "application_archive_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "build_recipe_normalization": "UTF-8 with LF line endings",
        "build_recipe_sha256": {name: hashlib.sha256(_normalized_text(Path(__file__).with_name(name).read_bytes())).hexdigest() for name in recipe},
        "files": {name: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)} for name, content in sorted(files.items())},
    }
    manifest_data = _json_bytes(manifest)
    files["manifest-standalone.json"] = manifest_data
    source = original["source"]
    revision = str(source["commit"])[:12] if source["commit"] else "source"
    if source["dirty"]:
        revision += "-dirty"
    stem = f"HWiNFOterm-{original['version']}-{revision}-windows-x64"
    payload = _zip_bytes(files)
    output_dir.mkdir(parents=True, exist_ok=True)
    outputs = {"archive": output_dir / (stem + ".zip"), "manifest": output_dir / (stem + "-manifest.json"),
               "checksums": output_dir / (stem + "-SHA256SUMS.txt")}
    checksum = f"{hashlib.sha256(payload).hexdigest()}  {outputs['archive'].name}\n".encode("ascii")
    for name, content in (("archive", payload), ("manifest", manifest_data), ("checksums", checksum)):
        _write_atomic(outputs[name], content)
    return outputs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application", type=Path, help="input from build_portable.py")
    runtime = parser.add_mutually_exclusive_group(required=True)
    runtime.add_argument("--runtime-zip", type=Path, help="already-downloaded pinned CPython archive; offline mode")
    runtime.add_argument("--download-runtime", action="store_true", help="download only the pinned official CPython archive")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    arguments = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory(prefix="HWiNFOterm runtime download ") as temporary:
            archive = arguments.runtime_zip
            if archive is None:
                lock = runtime_lock()
                archive = download_runtime(Path(temporary) / lock["filename"], lock)
            result = build(arguments.application, archive, arguments.output_dir)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(2, f"Standalone build failed: {exc}\n")
    for path in result.values():
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
