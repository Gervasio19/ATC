# Builds, releases and downloads (CI/CD)

This page explains how ATC Simulator is built and published automatically with GitHub Actions, how to publish
a new version, how to reproduce each build on your own computer, and what to do when something fails.

- [Overview](#overview)
- [Development builds (every push to main)](#development-builds)
- [Official releases (version tags)](#official-releases)
- [Publishing a new version, step by step](#publishing-a-new-version)
- [Installing the downloads](#installing-the-downloads)
- [Building locally](#building-locally)
- [Troubleshooting](#troubleshooting)
- [Supported systems and known limitations](#supported-systems-and-known-limitations)
- [Maintenance](#maintenance)
- [End-to-end acceptance checklist](#end-to-end-acceptance-checklist)

## Overview

```
push to main ──► ci.yml ─────┐                                   ┌─► Actions artifacts (30 days)
                             ├─► build.yml (shared build) ───────┤
push tag v1.2.3 ► release.yml┘                                   └─► release.yml "publish" ─► GitHub Release

build.yml:
  metadata ─► tests (Windows, 466 unit tests) ─┬─► windows  : PyInstaller → self-test → Inno Setup → install/upgrade/uninstall test
                                               ├─► macos ARM64 (macos-15)        : PyInstaller .app → arch check → self-test → DMG → self-test from DMG
                                               ├─► macos Intel (macos-15-intel)  : same, natively on Intel
                                               └─► linux (ubuntu-22.04)          : PyInstaller → self-test (Xvfb) → AppImage + .deb
                                                                                    → install & self-test in clean Ubuntu 22.04 / 24.04 / Debian 12 containers
```

| File | Purpose |
| --- | --- |
| `.github/workflows/build.yml` | The one build definition (reusable workflow). Both development builds and releases use it, so a release is built exactly like the development builds you tested. |
| `.github/workflows/ci.yml` | Runs `build.yml` on every push to `main` and on demand (**Run workflow** button). Uploads artifacts only. |
| `.github/workflows/release.yml` | Runs `build.yml` for a `v*` tag, then creates the GitHub Release with the five installers. |
| `build_windows.ps1`, `build_release.ps1` | The existing Windows build, used unchanged by CI (`-OutputDirectory` points at the runner's temp folder). |
| `tools/test_installer.ps1` | Silent install, upgrade, installed-copy self-test, launch and uninstall of the Windows installer. |
| `packaging/macos/build_macos.sh` | macOS `.app` + DMG build and checks. |
| `packaging/linux/build_linux.sh` | Linux AppImage + `.deb` build and checks. |
| `packaging/linux/test_packages_in_containers.sh` | Installs the `.deb` (and runs the AppImage) in clean Docker containers. |
| `tools/check_version.py` | Fails if the version differs between the three files that hold it, or from the release tag, or if the tag is not newer than the latest published stable release (Semantic Versioning order). |
| `tools/release_preflight.sh` | Read-only release checks (no existing release for the tag, version order). Runs before the builds and again just before publishing. |
| `tools/write_build_info.py` | Writes `build-info.json` / `BUILD-INFO-*.txt`: version, commit, tag, build date, build type. |

**What "passed" means.** A platform job only uploads its package after all of its checks passed:

- **All platforms:** the packaged application runs `--self-test`. This opens the main menu, starts Tower, Approach and En-route at VVTS, exercises the runway panel and asks the audio stack to play a tone and speak. If no report comes back within 5 minutes, the job fails.
- **Windows:** the installer is installed silently, upgraded, self-tested from the installed copy, launched for 5 seconds and uninstalled.
- **macOS:** every Mach-O binary in the `.app` must contain the runner's architecture. The Qt `cocoa` platform plugin and the game data must be present. The ad-hoc signature must verify. The self-test runs a second time from the mounted, read-only DMG.
- **Linux:**
  - the executable must be x86-64;
  - the Qt `xcb` plugin and the game data must be present;
  - the self-test runs on a real X server (Xvfb);
  - the system-library dependencies of the `.deb` are derived from the bundle with `ldd` (see `ATC-Simulator-Linux-x86_64.deps.txt`);
  - the `.deb` is installed with `apt` in clean Ubuntu 22.04, Ubuntu 24.04 and Debian 12 containers, where the `.deb` and the AppImage both run the self-test, and the package is then removed.

The self-test can only tell that the audio system *started* playback, not that a person could hear it. On CI
machines there is no sound card, so `tone_started`/`speech` may be `false` there; that is reported in the log but
does not fail the build.

## Development builds

Every push to `main` runs **Development build** (`ci.yml`). Nothing is published to the Releases page.

To download the newest development build:

1. Open [Actions → Development build, branch main, successful runs](https://github.com/Gervasio19/ATC/actions/workflows/ci.yml?query=branch%3Amain+is%3Asuccess).
2. Click the top run (the newest successful one). Its title is the commit message.
3. Scroll to **Artifacts** and download the one for your system:

| Artifact name | Contains |
| --- | --- |
| `ATC-Simulator-Windows-x64-dev-<version>-<yyyymmdd-hhmm>-<commit>` | `ATC-Simulator-Setup.exe` |
| `ATC-Simulator-macOS-ARM64-dev-…` | `ATC-Simulator-macOS-ARM64.dmg` |
| `ATC-Simulator-macOS-Intel-dev-…` | `ATC-Simulator-macOS-Intel.dmg` |
| `ATC-Simulator-Linux-x86_64-dev-…` | `.AppImage`, `.deb`, dependency report |

Every artifact also contains a `.sha256` checksum per file and `BUILD-INFO-<platform>.txt`. That file records the version, build type (`Development`), full commit SHA, build date (UTC) and a link to the run.
The installed application carries the same information in `build-info.json`:
- Windows: in the install folder.
- macOS: in `ATC Simulator.app/Contents/Resources/`.
- Linux: in `/opt/atc-simulator/`, or inside the AppImage.

Notes:
- Downloading artifacts requires being signed in to GitHub. Artifacts arrive as `.zip` files; unzip first.
- Artifacts are kept for **30 days**, then deleted automatically, so history does not grow forever.
- If one platform fails, the run is red and that platform has **no** artifact. The other platforms' artifacts are still uploaded, because each one passed its own checks. For a complete, fully green set, use a run with a green check mark (the link above shows only those).
- You can also start a development build by hand: Actions → Development build → **Run workflow**.

## Official releases

Pushing a tag named `v<MAJOR>.<MINOR>.<PATCH>` (for example `v0.2.0`) runs **Release** (`release.yml`). In order:

1. **Preflight**, in about a minute and before any build starts:
   - no release may already exist for the tag;
   - the tag must match the version in the code;
   - the tag must be newer than every published stable release, using Semantic Versioning order (`v0.10.0` > `v0.9.0`, `v1.0.0` > `v1.0.0-rc.2` > `v1.0.0-rc.1`).

   An older or duplicate tag stops here.
2. The exact tagged commit is checked out.
3. `tools/check_version.py --tag` stops the release if the tag does not match the version in the code.
4. The full build, with the same tests and checks as above, runs for all four targets.
5. The publish job repeats the preflight checks, in case another release was published during the build. It then checks that all five installers exist, are not empty and match their checksums. It writes `SHA256SUMS.txt` and the release notes: version, build date, commit SHA, download table and the commits since the previous tag.
6. It creates the GitHub Release, marks it **Latest**, and attaches:

| Asset | For |
| --- | --- |
| `ATC-Simulator-Setup.exe` | Windows 10/11 x64 |
| `ATC-Simulator-macOS-ARM64.dmg` | macOS on Apple Silicon (arm64) |
| `ATC-Simulator-macOS-Intel.dmg` | macOS on Intel (x86_64) |
| `ATC-Simulator-Linux-x86_64.AppImage` | Linux x86_64, portable |
| `ATC-Simulator-Linux-x86_64.deb` | Ubuntu 22.04+ / Debian 12+ x86_64 |
| `SHA256SUMS.txt` | Checksums of the five files |

The file names never change between versions. That makes these permanent links always point at the newest official release:

- Release page: <https://github.com/Gervasio19/ATC/releases/latest>
- <https://github.com/Gervasio19/ATC/releases/latest/download/ATC-Simulator-Setup.exe>
- <https://github.com/Gervasio19/ATC/releases/latest/download/ATC-Simulator-macOS-ARM64.dmg>
- <https://github.com/Gervasio19/ATC/releases/latest/download/ATC-Simulator-macOS-Intel.dmg>
- <https://github.com/Gervasio19/ATC/releases/latest/download/ATC-Simulator-Linux-x86_64.AppImage>
- <https://github.com/Gervasio19/ATC/releases/latest/download/ATC-Simulator-Linux-x86_64.deb>

Safety rules built into the release workflow:
- Only `v*` tags publish releases; pushes to `main` never do.
- If a release for the tag already exists, the workflow **stops without changing it**.
- If any platform fails, nothing is published.
- A tag with a suffix (`v0.3.0-rc.1`) is published as a **pre-release**, which never becomes "Latest".
- The workflow token can only write repository contents (releases). It cannot push code, change settings or touch other repositories. No other secrets are used.

## Publishing a new version

The version is written in three files. All three must agree; the release fails otherwise.

| File | What to change (example 0.2.0 → 0.3.0) |
| --- | --- |
| `atc/__init__.py` | `__version__ = "0.3.0"` |
| `version_info.txt` | `filevers=(0, 3, 0, 0)`, `prodvers=(0, 3, 0, 0)`, `FileVersion` and `ProductVersion` `'0.3.0'` |
| `installer/ATC-Simulator.iss` | `#define AppVersion "0.3.0"`, `VersionInfoVersion=0.3.0.0` |

Then, in PowerShell in the project folder:

```powershell
python tools/check_version.py              # must print 0.3.0
git add atc/__init__.py version_info.txt installer/ATC-Simulator.iss
git commit -m "Version 0.3.0"
git push origin main                       # wait for the green Development build first
git tag -a v0.3.0 -m "ATC Simulator 0.3.0"
git push origin v0.3.0                     # starts the Release workflow
```

Watch it under **Actions → Release**. It takes roughly 30–40 minutes: the tests take about 10 minutes, then the four builds run in parallel. When it is green, the release appears on the Releases page as **Latest**.

**If a release run fails:** nothing has been published.
- If the cause was temporary (a runner or network problem), open the run and click **Re-run failed jobs**. The tag is unchanged.
- If the code needs fixing, fix it on `main`, bump to the next patch version (for example 0.3.1) and tag that. Do not move or re-create a tag that has already been pushed: people may already have it.

## Installing the downloads

**Windows.** Run `ATC-Simulator-Setup.exe`. The installer is not code-signed, so SmartScreen may show "Windows protected your PC": click **More info → Run anyway**. It installs per-user (no administrator rights) to `%LOCALAPPDATA%\Programs\ATC Simulator` and can be removed from *Settings → Apps*.

**macOS.** Open the DMG that matches your Mac: Apple menu → **About This Mac** shows "Chip: Apple M…" (use ARM64) or "Processor: Intel…" (use Intel). Drag **ATC Simulator** to **Applications**.
- The app is **ad-hoc signed only**: it has no Apple Developer ID and is **not notarized**. The first time you open it, macOS says it cannot verify the developer or that the app "cannot be opened". Click **Done**, then open **System Settings → Privacy & Security**, scroll down and click **Open Anyway** for ATC Simulator. You only do this once.
- If macOS says the app "is damaged", the download quarantine flag is the cause. Run `xattr -dr com.apple.quarantine "/Applications/ATC Simulator.app"` in Terminal, then open it again.
- The ARM64 build does not run on Intel Macs, and the Intel build is not tested under Rosetta. Use the matching download.

**Linux AppImage.** `chmod +x ATC-Simulator-Linux-x86_64.AppImage && ./ATC-Simulator-Linux-x86_64.AppImage`.
- It needs FUSE. On Ubuntu 22.04 install `libfuse2`; on 24.04 install `libfuse2t64`. Without FUSE, run it with `--appimage-extract-and-run`.
- It uses the system's graphics, X11/xcb and font libraries. These are listed in `ATC-Simulator-Linux-x86_64.deps.txt` (in the development artifact). A normal desktop installation usually has them; `libxcb-cursor0` is the one most often missing.

**Linux .deb.** Run `sudo apt install ./ATC-Simulator-Linux-x86_64.deb`. apt installs the required libraries. Start **ATC Simulator** from the applications menu or with `atc-simulator`, and remove it with `sudo apt remove atc-simulator`. Spoken pilot audio needs `speech-dispatcher`, which apt installs as a recommended package.

Settings and saves are stored outside the program:
- Windows: `%APPDATA%\ATC Simulator`.
- macOS and Linux: `~/.config/ATC Simulator`.

Uninstalling or upgrading never removes them.

## Building locally

### Windows (unchanged)

Requirements: Python 3.11+ (3.13 is what CI uses) on `PATH`, and [Inno Setup](https://jrsoftware.org/isdl.php) 6 or 7.

```powershell
python -m pip install -r requirements.txt
.\build_release.ps1 -OutputDirectory E:\ATC      # tests, package, self-test, installer → E:\ATC\ATC-Simulator-Setup.exe
.\tools\test_installer.ps1 -SetupExe E:\ATC\ATC-Simulator-Setup.exe
```

Without `-OutputDirectory`, the installer goes to the project folder, as before. `.\build_windows.ps1` alone only produces `dist\ATC-Simulator\`. CI runs exactly these scripts; the only differences are that it passes a temporary output folder, and passes `-SkipTests` because the separate test job has already run the tests.

Local builds record `build_type: Local` and the current commit in `build-info.json`.

### macOS (on the Mac whose architecture you are building for)

```bash
python3 -m pip install -r requirements.txt -r packaging/macos/requirements-macos.txt
bash packaging/macos/build_macos.sh arm64  out   # on Apple Silicon → out/ATC-Simulator-macOS-ARM64.dmg
bash packaging/macos/build_macos.sh x86_64 out   # on an Intel Mac  → out/ATC-Simulator-macOS-Intel.dmg
```

The script refuses to build an architecture other than the machine's own: there is deliberately no cross-building. Python must be a native interpreter, not running under Rosetta. Use a virtual environment if your system Python is managed by Homebrew.

### Linux (Ubuntu 22.04 or Debian 12 recommended; build on the oldest system you want to support)

```bash
sudo bash packaging/linux/install_build_deps.sh
python3 -m pip install -r requirements.txt
bash packaging/linux/build_linux.sh out
bash packaging/linux/test_packages_in_containers.sh out              # optional, needs Docker
bash packaging/linux/test_packages_in_containers.sh out debian:12    # or only selected images
```

The script downloads two pinned AppImage tools (appimagetool 1.9.1 and type2-runtime 20251108) and verifies their SHA-256 checksums before use.

### Tests only

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s tests
```

## Troubleshooting

Open the failed run in **Actions**, click the red job, then the red step. Every job prints what it checked.

| Symptom | Likely cause and fix |
| --- | --- |
| *Version check* fails: "Version mismatch between files" | One of the three version files was not updated. Run `python tools/check_version.py` locally and fix the file it names. |
| *Version check* fails: "Tag 'vX' does not match" | The tag was pushed for a commit whose code has another version. Bump the version, commit, and tag a **new** version. |
| *Unit tests* fail | A real test failure. Reproduce it locally with the command above. Nothing is built or published until the tests pass. |
| Windows: "Packaged self-test failed" or "did not finish within 5 minutes" | The frozen app could not start: a missing module or data file, or a Qt plugin problem. The traceback is printed in the step log; the `logs-windows-…` artifact holds the build transcript and self-test report. Reproduce with `dist\ATC-Simulator\ATC-Simulator.exe --self-test report.json`. |
| Windows: "Inno Setup compiler (ISCC.exe) is required" | The runner image no longer has Inno Setup 6. The workflow tries Chocolatey; if that fails too, pin `runs-on` to an image that has it. |
| macOS: "Requested x86_64 but this machine is arm64" | The Intel runner label changed or was retired. See [Maintenance](#maintenance). The script never builds Intel on ARM. |
| macOS: "N Mach-O files lack arm64/x86_64" | A dependency shipped a single-architecture binary for the wrong platform. Pin that dependency to a version with universal2 or native wheels. |
| macOS: `hdiutil create` failed three times | A temporary runner problem. Re-run the failed job. |
| Linux: "core components have unresolved libraries" | A system library is missing on the build machine. Add the package to `packaging/linux/install_build_deps.sh`. |
| Linux: container test fails on one distribution | The `.deb` is missing a dependency there, or that distribution's glibc is too old. The log shows apt's or Qt's message (for example `could not load the Qt platform plugin "xcb"` plus the missing library). |
| Release: "A release for vX already exists" | Releases are never overwritten. Publish the next version instead. |
| Release: "Tag 'vX' is not newer than the latest published stable release" | Versions only go up. Bump to a version above the newest release, commit, and tag that. Pre-releases must also be above the newest stable release; for example, after `v1.0.0` use `v1.1.0-rc.1`, not `v1.0.0-rc.3`. |
| Release: "Missing or empty release asset" | A platform job did not upload its package. Check the build jobs above it. |
| Any job: "The job running on runner … has exceeded the maximum execution time" | A hang. Re-run once; if it repeats, the step log shows where it stopped. |

To check the workflow files yourself before pushing, you can run [actionlint](https://github.com/rhysd/actionlint) and `shellcheck` on `packaging/**/*.sh`.

## Supported systems and known limitations

| Target | Built on | Tested in CI | Expected to work on |
| --- | --- | --- | --- |
| Windows x64 `.exe` | `windows-2025` | Windows Server 2025: packaged self-test, silent install/upgrade/uninstall, installed self-test, launch | Windows 10/11 64-bit |
| macOS ARM64 `.dmg` | `macos-15` (Apple Silicon) | macOS 15 arm64: self-test of the `.app` and from the DMG, launch | Apple Silicon Macs on the macOS versions PySide6 supports |
| macOS Intel `.dmg` | `macos-15-intel` | macOS 15 x86_64: same checks | Intel Macs on the macOS versions PySide6 supports |
| Linux AppImage | `ubuntu-22.04` | Ubuntu 22.04 runner, plus clean Ubuntu 22.04, 24.04 and Debian 12 containers (Xvfb) | x86_64 distributions with glibc ≥ 2.35 and the listed X11/OpenGL libraries |
| Linux `.deb` | `ubuntu-22.04` | apt install, self-test and removal in clean Ubuntu 22.04, 24.04 and Debian 12 containers | Ubuntu 22.04+, Debian 12+ and derivatives |

Limitations, stated plainly:
- **The pipeline has not yet run on GitHub.** It was written and checked locally (workflow structure, script syntax, the Windows packaging and self-test on a development PC). The first push to GitHub is its first real run.
- **Code signing.** Nothing is code-signed with a paid certificate. Windows shows SmartScreen warnings. macOS builds are ad-hoc signed and not notarized, so Gatekeeper asks for confirmation (see above). Adding Developer ID signing and notarization later needs an Apple Developer account, with the certificate stored as repository secrets.
- **GUI testing.** The tests drive the real application objects (windows, sessions, audio stack) without a person. They cannot judge visual correctness or audible sound.
- **Unit tests.** The 466 unit tests run on Windows, the main platform. On macOS and Linux the packaged self-test is the check: it exercises the main flows, but not every unit test.
- **Linux scope.** No Wayland-specific testing: Qt uses XWayland through the `xcb` plugin. No Fedora, Arch or openSUSE testing, and no ARM64 Linux build. The AppImage does not bundle X11/OpenGL/glibc, by AppImage convention. Text-to-speech on Linux needs `speech-dispatcher` and a voice.
- **Intel Mac runners are being phased out by GitHub.** `macos-15-intel` is the last Intel image family. When GitHub retires it, the Intel DMG job will fail visibly; it will not quietly switch to ARM. The alternatives then are a self-hosted Intel Mac runner, or dropping the Intel DMG and documenting that.
- **Development artifacts** need a GitHub login to download and expire after 30 days.

## Maintenance

- **Runner images.**
  - The workflow pins `windows-2025`, `macos-15`, `macos-15-intel`, `ubuntu-22.04` and `ubuntu-24.04`.
  - GitHub announces retirements on the [runner-images](https://github.com/actions/runner-images) page.
  - When `ubuntu-22.04` is retired, move the Linux build to `ubuntu-24.04`. The minimum glibc then becomes 2.39 (Ubuntu 24.04+, Debian 13+); update this page and the README.
- **Action versions.** `actions/checkout@v7`, `actions/setup-python@v7`, `actions/upload-artifact@v7`, `actions/download-artifact@v8`. Update the major versions when GitHub deprecates them.
- **AppImage tools.** To update them, change the URLs and SHA-256 values at the top of `packaging/linux/build_linux.sh`.
- **Python dependencies.** `requirements.txt` allows PySide6 6.x and PyInstaller 6.x, so a new minor release is picked up automatically, and the self-tests catch packaging regressions. Pin exact versions if you need fully reproducible builds.

## End-to-end acceptance checklist

Run through this once after the pipeline files are first pushed:

1. **Push to `main` → development build.** Actions → *Development build* shows a run for the commit. All six jobs are green: version check, unit tests, Windows, macOS ARM64, macOS Intel, Linux. The run summary lists the packages with sizes and SHA-256.
2. **Download the development installer.** The run page lists four `…-dev-0.2.0-<date>-<sha>` artifacts. Download the Windows one, unzip it, and check that `BUILD-INFO-Windows-x64.txt` shows `Build Type: Development` and the commit you pushed. Install and start the game.
3. **Push a version tag → official release.** `git tag -a v0.2.0 -m "ATC Simulator 0.2.0" && git push origin v0.2.0`. Actions → *Release* is green, and Releases shows **ATC Simulator 0.2.0** marked **Latest** with five installers and `SHA256SUMS.txt`.
4. **Download from the latest-release URLs.** Each link in [Official releases](#official-releases) downloads the file (the same as the release assets). On each machine, verify the file with `SHA256SUMS.txt` and install it: Windows, Apple Silicon Mac, Intel Mac, Linux.
5. **Development builds do not overwrite releases.** Push any commit to `main`. Then:
   - a new development run appears;
   - the Releases page is unchanged;
   - `releases/latest` still serves 0.2.0;
   - the `build-info.json` in a newly downloaded release asset still says `Stable Release` and the tag.
6. **README links.**
   - The badges show build status and the latest release.
   - Every download link in the README table resolves to the matching asset of the latest release.
   - The "latest successful development build" link opens the filtered Actions list.
