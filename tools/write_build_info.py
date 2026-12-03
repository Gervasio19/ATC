"""Write build-info.json (and optionally BUILD-INFO.txt) so every package can be traced to its source.

Values come from environment variables set by CI; local builds fall back to git and the clock:
  ATC_BUILD_TYPE     "Development", "Stable Release", "Pre-release" (default "Local")
  ATC_BUILD_COMMIT   full commit SHA          (default: git rev-parse HEAD, else "unknown")
  ATC_BUILD_TAG      git tag, if any           (default: "")
  ATC_BUILD_DATE     ISO-8601 UTC timestamp    (default: now)
  ATC_BUILD_RUN_URL  link to the CI run        (default: "")

Usage: python tools/write_build_info.py --platform "Windows x64" --json <file> [--text <file>]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _git_commit() -> str:
    try:
        result = subprocess.run(["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "HEAD"],
                                cwd=ROOT, capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def collect(platform: str) -> dict:
    from atc import __version__

    return {
        "product": "ATC Simulator",
        "version": __version__,
        "build_type": os.environ.get("ATC_BUILD_TYPE") or "Local",
        "platform": platform,
        "commit": os.environ.get("ATC_BUILD_COMMIT") or _git_commit(),
        "tag": os.environ.get("ATC_BUILD_TAG", ""),
        "build_date": os.environ.get("ATC_BUILD_DATE")
        or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "run_url": os.environ.get("ATC_BUILD_RUN_URL", ""),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--platform", required=True)
    parser.add_argument("--json", required=True, type=Path)
    parser.add_argument("--text", type=Path)
    args = parser.parse_args()
    info = collect(args.platform)
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    if args.text:
        lines = [f"{key.replace('_', ' ').title()}: {value or '-'}" for key, value in info.items()]
        args.text.parent.mkdir(parents=True, exist_ok=True)
        args.text.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(info))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
