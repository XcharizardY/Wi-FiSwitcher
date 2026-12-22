$ErrorActionPreference = "Stop"

function Invoke-Checked {
    param([string]$Label, [scriptblock]$Command)
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Label failed with exit code $LASTEXITCODE"
    }
}

Invoke-Checked "Tests" { python -m pytest -q }
Invoke-Checked "GUI build" {
    python -m PyInstaller --noconfirm --onefile --windowed --name WifiPicker `
        --paths src --icon "src\wifipicker\assets\logo.ico" `
        --add-data "src\wifipicker\assets;wifipicker\assets" run_wifipicker.py
}
Invoke-Checked "CLI build" {
    python -m PyInstaller --noconfirm --onefile --console --name wifipicker-cli `
        --paths src --icon "src\wifipicker\assets\logo.ico" run_cli.py
}
Write-Host "Built dist\WifiPicker.exe and dist\wifipicker-cli.exe"
