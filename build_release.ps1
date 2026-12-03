param(
    [string]$InnoCompiler = "",
    # Where the installer is written. Default: the project's main folder. The installer is never left in dist\.
    [string]$OutputDirectory = "",
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot
if (-not $OutputDirectory) { $OutputDirectory = $ProjectRoot }
$LogDirectory = Join-Path $ProjectRoot "build\logs"
New-Item -ItemType Directory -Force -Path $LogDirectory | Out-Null
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$LogFile = Join-Path $LogDirectory "release-$Stamp.log"
Start-Transcript -Path $LogFile -Force | Out-Null

try {
    # Fail early, and clearly, if the release destination cannot be used. Nothing is placed elsewhere silently.
    $Qualifier = Split-Path -Qualifier $OutputDirectory -ErrorAction SilentlyContinue
    if ($Qualifier -and -not (Test-Path -LiteralPath "$Qualifier\")) {
        throw "Release destination drive $Qualifier is not available. Re-run with -OutputDirectory <path> to choose another location."
    }
    try { New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null }
    catch { throw "Cannot create release destination '$OutputDirectory': $_. Re-run with -OutputDirectory <path>." }
    $FinalSetup = Join-Path $OutputDirectory "ATC-Simulator-Setup.exe"

    $Python = Get-Command python -ErrorAction Stop
    $VersionText = & $Python.Source --version 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Python check failed: $VersionText" }
    Write-Host "Environment: $VersionText"
    & $Python.Source -c "import PySide6, PyInstaller, PySide6.QtMultimedia, PySide6.QtTextToSpeech"
    if ($LASTEXITCODE -ne 0) { throw "Missing release dependencies. Run: python -m pip install -r requirements.txt" }

    if (-not $SkipTests) {
        $env:QT_QPA_PLATFORM = "offscreen"
        & $Python.Source -m unittest discover -s tests
        $TestExit = $LASTEXITCODE
        Remove-Item Env:\QT_QPA_PLATFORM -ErrorAction SilentlyContinue
        if ($TestExit -ne 0) { throw "Automated tests failed with exit code $TestExit." }
    }

    & (Join-Path $ProjectRoot "build_windows.ps1")
    if ($LASTEXITCODE -ne 0) { throw "Application packaging failed with exit code $LASTEXITCODE." }
    $ApplicationExe = Join-Path $ProjectRoot "dist\ATC-Simulator\ATC-Simulator.exe"
    if (-not (Test-Path -LiteralPath $ApplicationExe -PathType Leaf)) { throw "Packaged application was not generated: $ApplicationExe" }

    # Traceability: build-info.json (version, commit, tag, date, build type) is installed next to the executable.
    & $Python.Source (Join-Path $ProjectRoot "tools\write_build_info.py") --platform "Windows x64" `
        --json (Join-Path $ProjectRoot "dist\ATC-Simulator\build-info.json")
    if ($LASTEXITCODE -ne 0) { throw "Writing build-info.json failed with exit code $LASTEXITCODE." }

    # Packaged self-test: starts the frozen application, the three positions and the audio stack.
    $SelfTestHome = Join-Path $env:TEMP ("ATC-SelfTest-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $SelfTestHome | Out-Null
    $SelfTestReport = Join-Path $SelfTestHome "self-test.json"
    $env:ATC_SIMULATOR_HOME = $SelfTestHome
    $SelfTest = Start-Process -FilePath $ApplicationExe -ArgumentList @("--self-test", "`"$SelfTestReport`"") -PassThru
    if (-not $SelfTest.WaitForExit(300000)) {
        Stop-Process -Id $SelfTest.Id -Force -ErrorAction SilentlyContinue
        throw "Packaged self-test did not finish within 5 minutes."
    }
    Remove-Item Env:\ATC_SIMULATOR_HOME -ErrorAction SilentlyContinue
    if (-not (Test-Path -LiteralPath $SelfTestReport)) { throw "Packaged self-test produced no report (exit $($SelfTest.ExitCode))." }
    $Report = Get-Content -LiteralPath $SelfTestReport -Raw | ConvertFrom-Json
    Copy-Item -LiteralPath $SelfTestReport -Destination (Join-Path $LogDirectory "self-test-$Stamp.json") -Force
    Remove-Item -LiteralPath $SelfTestHome -Recurse -Force
    if (-not $Report.ok) { throw "Packaged self-test failed: $($Report.error)" }
    Write-Host ("Packaged self-test: ok. Tones loaded: {0}; tone playback started: {1}; voice available: {2}; speech started: {3}" -f `
        $Report.tone_files_loaded.Count, $Report.tone_playback_started, $Report.audio.voice, $Report.speech_started)

    if (-not $InnoCompiler) {
        $Candidates = @(
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 7\ISCC.exe"),
            (Join-Path $env:ProgramFiles "Inno Setup 7\ISCC.exe"),
            (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 7\ISCC.exe"),
            (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
            (Join-Path $env:TEMP "ATC-InnoSetup\ISCC.exe")
        )
        $Found = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($Found) { $InnoCompiler = $Found.Source }
        else { $InnoCompiler = $Candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1 }
    }
    if (-not $InnoCompiler -or -not (Test-Path -LiteralPath $InnoCompiler -PathType Leaf)) {
        throw "Inno Setup compiler (ISCC.exe) is required. Install it from https://jrsoftware.org/isdl.php or pass -InnoCompiler <path>."
    }

    # Compile straight into the release folder so no installer copy is left under dist\.
    $BuildStarted = Get-Date
    & $InnoCompiler "/O$OutputDirectory" (Join-Path $ProjectRoot "installer\ATC-Simulator.iss")
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed with exit code $LASTEXITCODE." }
    if (-not (Test-Path -LiteralPath $FinalSetup -PathType Leaf)) { throw "Final installer is missing at $FinalSetup" }
    $FinalItem = Get-Item -LiteralPath $FinalSetup
    if ($FinalItem.LastWriteTime -lt $BuildStarted.AddSeconds(-5)) { throw "Installer at $FinalSetup was not refreshed by this build." }
    $FinalHash = (Get-FileHash -LiteralPath $FinalSetup -Algorithm SHA256).Hash
    $Stale = Join-Path $ProjectRoot "dist\installer"
    if (Test-Path -LiteralPath $Stale) { Remove-Item -LiteralPath $Stale -Recurse -Force }
    Write-Host ("Release installer: {0}" -f $FinalSetup)
    Write-Host ("Size: {0:N0} bytes ({1:N1} MB)   SHA256: {2}" -f $FinalItem.Length, ($FinalItem.Length / 1MB), $FinalHash)
    Write-Host "Release build passed. Log: $LogFile"
}
catch {
    Write-Host "Release build failed: $_"
    Write-Host "Failure log: $LogFile"
    exit 1
}
finally {
    Stop-Transcript | Out-Null
}
