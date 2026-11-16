$ErrorActionPreference = "Stop"

python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name ATC-Simulator `
    --onedir `
    --add-data "data;data" `
    main.py

Write-Host "Build output: dist\ATC-Simulator\ATC-Simulator.exe"
