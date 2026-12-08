"""Launch the checked-out or portable application without installing a package.

This small bootstrap deliberately parses on older Python versions so that the
minimum-version error is readable before any application module is imported.
"""

import sys


def main():
    if sys.version_info < (3, 11):
        print("HWiNFOterm needs Python 3.11 or newer.", file=sys.stderr)
        return 2

    from pathlib import Path

    root = Path(__file__).resolve().parent
    source = root / "src"
    archive = root / "hwinfo-term.pyz"
    if (source / "hwinfo_term" / "cli.py").is_file():
        sys.path.insert(0, str(source))
    elif archive.is_file():
        sys.path.insert(0, str(archive))
    else:
        print(
            "HWiNFOterm application files are missing. Extract the entire portable "
            "ZIP or use a complete source checkout.",
            file=sys.stderr,
        )
        return 2

    from hwinfo_term.cli import main as application_main

    return application_main()


if __name__ == "__main__":
    raise SystemExit(main())
