"""Check that the application version is the same everywhere it is written, and optionally matches a tag.

The version lives in three files that the build reads:
  atc/__init__.py               __version__ = "X.Y.Z"      (shown in the app, recorded by the self-test)
  version_info.txt              FileVersion / ProductVersion (Windows .exe properties)
  installer/ATC-Simulator.iss   AppVersion                  (Windows installer)

Usage:
  python tools/check_version.py                 # prints the version, fails if the files disagree
  python tools/check_version.py --tag v0.2.0    # also fails unless the tag is v<version> (or v<version>-<suffix>)
  python tools/check_version.py --tag v0.3.0 --published-stable-tags v0.1.0 v0.2.0
                                                # also fails unless the tag is newer (Semantic Versioning 2.0.0
                                                # precedence) than every published stable release
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent


def read_versions() -> dict[str, str]:
    found: dict[str, str] = {}
    init = (ROOT / "atc" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', init, re.MULTILINE)
    found["atc/__init__.py"] = match.group(1) if match else "<missing>"
    info = (ROOT / "version_info.txt").read_text(encoding="utf-8")
    for key in ("FileVersion", "ProductVersion"):
        match = re.search(rf"StringStruct\('{key}',\s*'([^']+)'\)", info)
        found[f"version_info.txt {key}"] = match.group(1) if match else "<missing>"
    match = re.search(r"filevers=\((\d+),\s*(\d+),\s*(\d+),", info)
    found["version_info.txt filevers"] = ".".join(match.groups()) if match else "<missing>"
    iss = (ROOT / "installer" / "ATC-Simulator.iss").read_text(encoding="utf-8")
    match = re.search(r'^#define AppVersion "([^"]+)"', iss, re.MULTILINE)
    found["installer/ATC-Simulator.iss AppVersion"] = match.group(1) if match else "<missing>"
    match = re.search(r"^VersionInfoVersion=(\d+\.\d+\.\d+)", iss, re.MULTILINE)
    found["installer/ATC-Simulator.iss VersionInfoVersion"] = match.group(1) if match else "<missing>"
    return found


TAG_PATTERN = re.compile(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?")


def semver_key(tag: str) -> tuple | None:
    """Sort key giving Semantic Versioning 2.0.0 precedence for a tag v<MAJOR>.<MINOR>.<PATCH>[-<pre-release>].

    Numbers compare numerically (v0.10.0 > v0.9.0); a version without pre-release ranks above the same version
    with one (v1.0.0 > v1.0.0-rc.1); pre-release identifiers compare left to right, numeric ones numerically
    and below alphanumeric ones, and a longer list ranks higher when all shared identifiers are equal.
    Returns None for tags that are not of this form.
    """
    match = TAG_PATTERN.fullmatch(tag)
    if not match:
        return None
    core = tuple(int(part) for part in match.group(1, 2, 3))
    if match.group(4) is None:
        return core + ((1,),)
    identifiers = tuple((0, int(item), "") if item.isdigit() else (1, 0, item) for item in match.group(4).split("."))
    return core + ((0,) + identifiers,)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag", help="release tag that must match the version, e.g. v0.2.0")
    parser.add_argument("--published-stable-tags", nargs="*", default=None, metavar="TAG",
                        help="tags of the already published stable releases; --tag must be newer than all of them")
    args = parser.parse_args()

    versions = read_versions()
    distinct = set(versions.values())
    if len(distinct) != 1:
        print("Version mismatch between files:", file=sys.stderr)
        for where, value in versions.items():
            print(f"  {where}: {value}", file=sys.stderr)
        return 1
    version = distinct.pop()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        print(f"Version '{version}' is not of the form MAJOR.MINOR.PATCH.", file=sys.stderr)
        return 1
    if args.tag is not None:
        tag = args.tag.removeprefix("refs/tags/")
        if semver_key(tag) is None or not re.fullmatch(rf"v{re.escape(version)}(-.+)?", tag):
            print(f"Tag '{tag}' does not match the application version {version}. "
                  f"Expected v{version} (or v{version}-rc.1 for a pre-release). "
                  "Bump the version in all three files, commit, then tag that commit.", file=sys.stderr)
            return 1
        if args.published_stable_tags:
            current = semver_key(tag)
            ranked = [(semver_key(item), item) for item in args.published_stable_tags]
            ignored = [item for key, item in ranked if key is None]
            if ignored:
                print(f"Ignoring published tags that are not v<MAJOR>.<MINOR>.<PATCH>: {', '.join(ignored)}",
                      file=sys.stderr)
            ranked = [(key, item) for key, item in ranked if key is not None]
            if ranked:
                newest_key, newest = max(ranked)
                if current <= newest_key:
                    kind = "pre-release" if "-" in tag else "release"
                    print(f"Tag '{tag}' is not newer than the latest published stable release '{newest}'. "
                          f"A {kind} must have a higher version (Semantic Versioning precedence); "
                          "existing releases are never replaced.", file=sys.stderr)
                    return 1
    elif args.published_stable_tags is not None:
        print("--published-stable-tags requires --tag.", file=sys.stderr)
        return 1
    print(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
