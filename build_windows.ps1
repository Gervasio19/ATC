$ErrorActionPreference = "Stop"

python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name ATC-Simulator `
    --onedir `
    --icon "assets\atc-simulator.ico" `
    --version-file "version_info.txt" `
    --add-data "data;data" `
    main.py

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}

Write-Host "Build output: dist\ATC-Simulator\ATC-Simulator.exe"
