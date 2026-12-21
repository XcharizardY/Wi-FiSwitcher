$ErrorActionPreference = "Stop"
python -m pytest
pyinstaller --noconfirm --onefile --windowed --name WifiPicker --paths src --icon "src\wifipicker\assets\logo.ico" --add-data "src\wifipicker\assets;wifipicker\assets" run_wifipicker.py
pyinstaller --noconfirm --onefile --console --name wifipicker-cli --paths src --icon "src\wifipicker\assets\logo.ico" run_cli.py
Write-Host "Built dist\WifiPicker.exe and dist\wifipicker-cli.exe"
