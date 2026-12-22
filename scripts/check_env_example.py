#!/usr/bin/env python3
"""Fail when settings.py reads an environment variable that .env.example does not document.

Extraction covers every django-environ read shape used in
``django-backend/soroscan/settings.py``:

- ``env("NAME")`` and typed variants such as ``env.int("NAME")``, ``env.bool("NAME")``,
  ``env.list("NAME")``, and django-environ shortcuts like ``env.db("DATABASE_URL")`` —
  including calls whose name argument is on the next line;
- ``os.environ["NAME"]``, ``os.environ.get("NAME")``, and ``"NAME" in os.environ``.

Documented names are the ``NAME=`` entries in ``django-backend/.env.example``, both
active entries and commented ``# NAME=`` placeholders. Variables that are read by
settings.py but intentionally undocumented are listed, one per line with a reason
comment, in ``scripts/env_example_allowlist.txt``.

Usage:

    python scripts/check_env_example.py            # check the repo (exit 1 on drift)
    python scripts/check_env_example.py --self-test # run the embedded unit test

Self-test example (what ``--self-test`` asserts):

    settings = '''
        A = env("A_MISSING")
        B = env.bool("B_DOCUMENTED", default=True)
        C = os.environ["C_MISSING"]
        D = "D_DOCUMENTED" in os.environ
    '''
    env_example = "B_DOCUMENTED=x\\n# D_DOCUMENTED=y\\n"
    missing = find_missing(settings, env_example, allowlist=set())
    assert missing == ["A_MISSING", "C_MISSING"], missing

Running the script on the current repository prints either

    OK: every environment variable read by settings.py is documented in .env.example

or one ``MISSING: NAME`` line per undocumented variable followed by a non-zero exit
status, which is what makes it usable as a CI gate.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = REPO_ROOT / "django-backend" / "soroscan" / "settings.py"
ENV_EXAMPLE_PATH = REPO_ROOT / "django-backend" / ".env.example"
ALLOWLIST_PATH = REPO_ROOT / "scripts" / "env_example_allowlist.txt"

NAME = r"[A-Z][A-Z0-9_]*"

# env("NAME") / env.int("NAME") / env.db("NAME") / any env.<method>("NAME"); the name
# argument may sit on the following line, as several settings.py calls do.
ENV_CALL_RE = re.compile(
    rf"\benv(?:\.[A-Za-z_][A-Za-z0-9_]*)?\(\s*[\"']({NAME})[\"']"
)
OS_ENVIRON_GET_RE = re.compile(rf"\bos\.environ(?:\.get)?\(\s*[\"']({NAME})[\"']")
OS_ENVIRON_SUBSCRIPT_RE = re.compile(rf"\bos\.environ\[\s*[\"']({NAME})[\"']\s*\]")
OS_ENVIRON_MEMBERSHIP_RE = re.compile(rf"[\"']({NAME})[\"']\s+in\s+os\.environ\b")

# NAME= entries in .env.example, active or commented out.
ENV_EXAMPLE_ENTRY_RE = re.compile(rf"^\s*#?\s*({NAME})=")
ALLOWLIST_ENTRY_RE = re.compile(rf"^\s*({NAME})\s*$")


def read_settings_names(settings_source: str) -> set[str]:
    """Return the environment variable names that ``settings_source`` reads."""
    names: set[str] = set()
    for pattern in (
        ENV_CALL_RE,
        OS_ENVIRON_GET_RE,
        OS_ENVIRON_SUBSCRIPT_RE,
        OS_ENVIRON_MEMBERSHIP_RE,
    ):
        names.update(pattern.findall(settings_source))
    return names


def read_env_example_names(env_example_source: str) -> set[str]:
    """Return the NAME= entries (active or commented) in ``env_example_source``."""
    names: set[str] = set()
    for line in env_example_source.splitlines():
        match = ENV_EXAMPLE_ENTRY_RE.match(line)
        if match:
            names.add(match.group(1))
    return names


def read_allowlist(path: Path) -> set[str]:
    """Return allow-listed variable names from ``path``; comments start with '#'."""
    if not path.exists():
        return set()
    names: set[str] = set()
    for line in path.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = ALLOWLIST_ENTRY_RE.match(stripped)
        if match:
            names.add(match.group(1))
    return names


def find_missing(
    settings_source: str, env_example_source: str, allowlist: set[str]
) -> list[str]:
    """Return sorted names read by settings but missing from .env.example (or allow-list)."""
    read = read_settings_names(settings_source)
    documented = read_env_example_names(env_example_source)
    return sorted(read - documented - allowlist)


def check(settings_path: Path, env_example_path: Path, allowlist_path: Path) -> list[str]:
    """Run the sync check against real files and return the missing variable names."""
    allowlist = read_allowlist(allowlist_path)
    missing = find_missing(
        settings_path.read_text(), env_example_path.read_text(), allowlist
    )
    if allowlist:
        print(f"allow-listed (intentionally undocumented): {len(allowlist)}")
    if missing:
        print("settings.py reads environment variables missing from .env.example:")
        for name in missing:
            print(f"MISSING: {name}")
        print(
            "Document each variable in django-backend/.env.example (a commented "
            "'# NAME=' placeholder is enough) or, if it is intentionally "
            "undocumented, add it to scripts/env_example_allowlist.txt with a reason."
        )
    else:
        print("OK: every environment variable read by settings.py is documented in .env.example")
    return missing


def self_test() -> None:
    """Embedded unit test for the extraction, documentation, and allow-list logic."""
    settings_source = """
        SECRET = env("SECRET")
        TIMEOUT = env.int("TIMEOUT", default=5)
        FLAGS = env.bool(
            "FLAGS",
            default=True,
        )
        DB = env.db("DATABASE_URL")
        DIRECT = os.environ["DIRECT"]
        MAYBE = os.environ.get("MAYBE")
        if "MEMBER" in os.environ:
            pass
        # Not variable reads: quoted dict keys and unrelated calls.
        _noise = {"BACKEND": "django", "read_env": 1}
        environ.Env.read_env(path)
    """
    names = read_settings_names(settings_source)
    assert names == {
        "SECRET",
        "TIMEOUT",
        "FLAGS",
        "DATABASE_URL",
        "DIRECT",
        "MAYBE",
        "MEMBER",
    }, names

    env_example_source = """
        # Plain prose comments are ignored, including SECRET mentioned in prose.
        SECRET=x
        TIMEOUT=5
        # FLAGS=True
        DIRECT=y
        MEMBER=z
        EXTRA_ONLY_IN_EXAMPLE=1
    """
    documented = read_env_example_names(env_example_source)
    assert documented == {
        "SECRET",
        "TIMEOUT",
        "FLAGS",
        "DIRECT",
        "MEMBER",
        "EXTRA_ONLY_IN_EXAMPLE",
    }, documented

    missing = find_missing(settings_source, env_example_source, allowlist=set())
    assert missing == ["DATABASE_URL", "MAYBE"], missing

    missing = find_missing(
        settings_source, env_example_source, allowlist={"DATABASE_URL", "MAYBE"}
    )
    assert missing == [], missing

    print("self-test passed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--settings",
        type=Path,
        default=SETTINGS_PATH,
        help=f"path to settings.py (default: {SETTINGS_PATH})",
    )
    parser.add_argument(
        "--env-example",
        type=Path,
        default=ENV_EXAMPLE_PATH,
        help=f"path to .env.example (default: {ENV_EXAMPLE_PATH})",
    )
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=ALLOWLIST_PATH,
        help=f"path to the undocumented-variable allow-list (default: {ALLOWLIST_PATH})",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run the embedded unit test instead of checking files",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        self_test()
        return 0

    missing = check(args.settings, args.env_example, args.allowlist)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
