param(
    [string]$InnoCompiler = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot
$LogDirectory = Join-Path $ProjectRoot "build\logs"
New-Item -ItemType Directory -Force -Path $LogDirectory | Out-Null
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$LogFile = Join-Path $LogDirectory "release-$Stamp.log"
Start-Transcript -Path $LogFile -Force | Out-Null

try {
    $Python = Get-Command python -ErrorAction Stop
    $VersionText = & $Python.Source --version 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Python check failed: $VersionText" }
    Write-Host "Environment: $VersionText"
    & $Python.Source -c "import PySide6, PyInstaller"
    if ($LASTEXITCODE -ne 0) { throw "Missing release dependencies. Run: python -m pip install -r requirements.txt" }

    & $Python.Source -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw "Automated tests failed with exit code $LASTEXITCODE." }

    & (Join-Path $ProjectRoot "build_windows.ps1")
    if ($LASTEXITCODE -ne 0) { throw "Application packaging failed with exit code $LASTEXITCODE." }
    $ApplicationExe = Join-Path $ProjectRoot "dist\ATC-Simulator\ATC-Simulator.exe"
    if (-not (Test-Path -LiteralPath $ApplicationExe -PathType Leaf)) { throw "Packaged application was not generated: $ApplicationExe" }

    if (-not $InnoCompiler) {
        $Candidates = @(
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 7\ISCC.exe"),
            (Join-Path $env:ProgramFiles "Inno Setup 7\ISCC.exe"),
            (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 7\ISCC.exe")
        )
        $Found = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($Found) { $InnoCompiler = $Found.Source }
        else { $InnoCompiler = $Candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1 }
    }
    if (-not $InnoCompiler -or -not (Test-Path -LiteralPath $InnoCompiler -PathType Leaf)) {
        throw "Inno Setup 7 compiler (ISCC.exe) is required. Install it from https://jrsoftware.org/isdl.php or pass -InnoCompiler <path>."
    }

    & $InnoCompiler (Join-Path $ProjectRoot "installer\ATC-Simulator.iss")
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed with exit code $LASTEXITCODE." }
    $SetupExe = Join-Path $ProjectRoot "dist\installer\ATC-Simulator-Setup.exe"
    if (-not (Test-Path -LiteralPath $SetupExe -PathType Leaf)) { throw "Installer output is missing: $SetupExe" }
    Write-Host "Release installer: $SetupExe"
    Write-Host "Release build passed. Log: $LogFile"
}
catch {
    Write-Error "Release build failed: $_"
    Write-Host "Failure log: $LogFile"
    exit 1
}
finally {
    Stop-Transcript | Out-Null
}
