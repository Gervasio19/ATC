param([Parameter(Mandatory=$true)][string]$SetupExe)

$ErrorActionPreference = "Stop"
$SetupExe = (Resolve-Path -LiteralPath $SetupExe).Path
$ExpectedSetupName = "ATC-Simulator-Setup.exe"
if ([IO.Path]::GetFileName($SetupExe) -ne $ExpectedSetupName) { throw "Expected $ExpectedSetupName, got $SetupExe" }
$TempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$TestRoot = Join-Path $TempRoot ("ATC-Installer-Smoke-" + [guid]::NewGuid().ToString("N"))
$InstallDir = Join-Path $TestRoot "Install"
$UserDataDir = Join-Path $TestRoot "UserData"
$Sentinel = Join-Path $UserDataDir "preserve-this-save.atc"

New-Item -ItemType Directory -Path $TestRoot,$UserDataDir | Out-Null
Set-Content -LiteralPath $Sentinel -Value "User save must survive installer upgrade and uninstall." -NoNewline
try {
    foreach ($Step in @("install", "upgrade")) {
        $Arguments = @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/DIR=`"$InstallDir`"")
        $Process = Start-Process -FilePath $SetupExe -ArgumentList $Arguments -PassThru -Wait -WindowStyle Hidden
        if ($Process.ExitCode -ne 0) { throw "Installer $Step failed with exit code $($Process.ExitCode)." }
        $InstalledExe = Join-Path $InstallDir "ATC-Simulator.exe"
        if (-not (Test-Path -LiteralPath $InstalledExe -PathType Leaf)) { throw "Installed executable missing after $Step." }
        $AviationDb = Join-Path $InstallDir "_internal\data\aviation.sqlite3"
        if (-not (Test-Path -LiteralPath $AviationDb -PathType Leaf)) {
            throw "Bundled aviation database missing after $Step."
        }
        if ((Get-Content -LiteralPath $Sentinel -Raw) -ne "User save must survive installer upgrade and uninstall.") {
            throw "External user data changed during $Step."
        }
    }
    $App = Start-Process -FilePath (Join-Path $InstallDir "ATC-Simulator.exe") -PassThru -WindowStyle Hidden
    Start-Sleep -Seconds 5
    if ($App.HasExited) { throw "Installed application exited during the 5-second launch check ($($App.ExitCode))." }
    Stop-Process -Id $App.Id -Force

    $Uninstaller = Join-Path $InstallDir "unins000.exe"
    if (-not (Test-Path -LiteralPath $Uninstaller -PathType Leaf)) { throw "Uninstaller was not installed." }
    $Removal = Start-Process -FilePath $Uninstaller -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART") -PassThru -Wait -WindowStyle Hidden
    if ($Removal.ExitCode -ne 0) { throw "Uninstall failed with exit code $($Removal.ExitCode)." }
    if (Test-Path -LiteralPath (Join-Path $InstallDir "ATC-Simulator.exe")) { throw "Application files remain after uninstall." }
    if (-not (Test-Path -LiteralPath $Sentinel -PathType Leaf)) { throw "Uninstall removed data outside the install directory." }
    Write-Host "Installer smoke passed: install, upgrade, launch, uninstall and external-save preservation."
}
finally {
    $ResolvedTempRoot = [IO.Path]::GetFullPath($TempRoot).TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
    $ResolvedTestRoot = [IO.Path]::GetFullPath($TestRoot)
    if (-not $ResolvedTestRoot.StartsWith($ResolvedTempRoot, [StringComparison]::OrdinalIgnoreCase) -or -not $ResolvedTestRoot.Contains("ATC-Installer-Smoke-")) {
        throw "Refusing to remove a path outside this installer test's temporary directory."
    }
    if (Test-Path -LiteralPath $ResolvedTestRoot) { Remove-Item -LiteralPath $ResolvedTestRoot -Recurse -Force }
}
