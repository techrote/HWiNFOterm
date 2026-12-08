"""Check the installed package from a temporary directory, with isolated Python."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from verify_portable import exercise_session_commands


def main():
    try:
        with tempfile.TemporaryDirectory(prefix="hwinfo installed ") as directory:
            command = [sys.executable, "-I", "-m", "hwinfo_term"]
            result = subprocess.run(
                [*command, "--demo", "--once", "--json"],
                cwd=directory, capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            if not result.returncode:
                operations = exercise_session_commands(command, Path(directory))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Installed-package smoke failed: {exc}", file=sys.stderr)
        return 1
    if result.returncode:
        print(result.stderr, file=sys.stderr, end="")
        return result.returncode
    document = json.loads(result.stdout)
    if document.get("provider") != "simulated-demo" or not document.get("readings"):
        print("Installed package did not produce an explicit demo snapshot.", file=sys.stderr)
        return 1
    print("Installed-package smoke passed outside the source checkout: " + ", ".join(operations))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
