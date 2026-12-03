"""Work out which system packages the PyInstaller bundle needs on Linux.

PyInstaller copies most shared libraries into the bundle; the rest (glibc, OpenGL/EGL, X11/xcb, fontconfig,
D-Bus, ...) must come from the host. This script runs `ldd` over the ELF files that the application really uses,
the way the bootloader resolves them (LD_LIBRARY_PATH = <bundle>/_internal), keeps the libraries resolved
outside the bundle, and maps each to its Debian package with `dpkg -S` on the build machine.

Optional Qt plugins the game does not use (Wayland, GTK theme, SQL drivers, ...) are not scanned, so they do
not add dependencies; if their libraries are missing on a user's machine Qt simply skips those plugins.

Usage: python3 packaging/linux/linux_deps.py <bundle-dir> --depends-out <file> [--report-out <file>]
Exit 1 if a library needed by the core (executable, Qt Core/Gui/Widgets/Multimedia, the xcb platform plugin)
cannot be resolved on the build machine.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

# Plugin folders that the game uses on Linux; other plugin folders are not scanned.
USED_PLUGIN_DIRS = {"xcbglintegrations", "imageformats", "iconengines", "multimedia", "texttospeech",
                    "platforminputcontexts", "generic"}
USED_PLATFORM_PLUGINS = {"libqxcb.so", "libqoffscreen.so", "libqminimal.so"}
CORE_PATTERNS = [re.compile(p) for p in (r"^ATC-Simulator$", r"libQt6(Core|Gui|Widgets|Multimedia|XcbQpa)\.so",
                                         r"^libqxcb\.so$", r"^libpyside6", r"^libshiboken6")]


def is_elf(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(4) == b"\x7fELF"
    except OSError:
        return False


def scanned(path: Path, bundle: Path) -> bool:
    parts = path.relative_to(bundle).parts
    if "plugins" not in parts:
        return True
    sub = parts[parts.index("plugins") + 1] if parts.index("plugins") + 1 < len(parts) else ""
    if sub == "platforms":
        return path.name in USED_PLATFORM_PLUGINS
    return sub in USED_PLUGIN_DIRS


def owner_package(library: str) -> str | None:
    candidates = {library, os.path.realpath(library)}
    for item in list(candidates):
        if item.startswith("/usr/lib/"):
            candidates.add(item[len("/usr"):])
        elif item.startswith("/lib/"):
            candidates.add("/usr" + item)
    for candidate in candidates:
        result = subprocess.run(["dpkg", "-S", candidate], capture_output=True, text=True)
        if result.returncode == 0 and result.stdout:
            return result.stdout.split(":", 1)[0].split(",")[0].strip()
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--depends-out", type=Path, required=True)
    parser.add_argument("--report-out", type=Path)
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    internal = bundle / "_internal"
    env = dict(os.environ, LD_LIBRARY_PATH=str(internal))

    external: dict[str, set[str]] = {}   # system library path -> files needing it
    missing: dict[str, set[str]] = {}    # unresolved soname -> files needing it
    core_missing: list[str] = []
    files = [p for p in bundle.rglob("*") if p.is_file() and not p.is_symlink() and is_elf(p) and scanned(p, bundle)]
    for path in files:
        result = subprocess.run(["ldd", str(path)], capture_output=True, text=True, env=env)
        rel = str(path.relative_to(bundle))
        for line in result.stdout.splitlines():
            line = line.strip()
            if "=> not found" in line:
                soname = line.split()[0]
                missing.setdefault(soname, set()).add(rel)
                if any(p.search(path.name) for p in CORE_PATTERNS):
                    core_missing.append(f"{rel}: {soname}")
                continue
            match = re.match(r"(\S+) => (/\S+)", line) or re.match(r"(/\S+) \(0x", line)
            if not match:
                continue
            resolved = match.group(2) if match.lastindex == 2 else match.group(1)
            if Path(resolved).resolve().is_relative_to(bundle):
                continue
            external.setdefault(resolved, set()).add(rel)

    packages: dict[str, set[str]] = {}
    unowned: list[str] = []
    for library in sorted(external):
        package = owner_package(library)
        if package:
            packages.setdefault(package, set()).add(Path(library).name)
        else:
            unowned.append(library)

    glibc = platform.libc_ver()[1] or "2.35"
    depends = []
    for package in sorted(packages):
        if package == "libc6":
            depends.append(f"libc6 (>= {glibc})")
        elif package.endswith("t64"):
            depends.append(f"{package} | {package[:-3]}")
        elif package.startswith("lib"):
            # Ubuntu 24.04 renamed some libraries for the 64-bit time_t transition (e.g. libglib2.0-0t64).
            depends.append(f"{package} | {package}t64")
        else:
            depends.append(package)
    args.depends_out.write_text(", ".join(depends) + "\n", encoding="utf-8")

    report = [f"ELF files scanned: {len(files)}", f"glibc on build machine: {glibc}", "",
              "System packages required (package: libraries):"]
    report += [f"  {name}: {', '.join(sorted(libs))}" for name, libs in sorted(packages.items())]
    if unowned:
        report += ["", "Resolved outside the bundle but not owned by a package:"] + [f"  {lib}" for lib in unowned]
    if missing:
        report += ["", "Not found on the build machine (optional features if not core):"]
        report += [f"  {soname}  <- {', '.join(sorted(users)[:3])}" for soname, users in sorted(missing.items())]
    text = "\n".join(report)
    print(text)
    print("\nDepends:", ", ".join(depends))
    if args.report_out:
        args.report_out.write_text(text + "\n\nDepends: " + ", ".join(depends) + "\n", encoding="utf-8")
    if core_missing:
        print("\nERROR: core components have unresolved libraries:\n  " + "\n  ".join(core_missing), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
