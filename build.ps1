$ErrorActionPreference = "Stop"
python -m pytest
pyinstaller --noconfirm --onefile --windowed --name WifiPicker --paths src run_wifipicker.py
pyinstaller --noconfirm --onefile --console --name wifipicker-cli --paths src run_cli.py
Write-Host "Built dist\WifiPicker.exe and dist\wifipicker-cli.exe"
