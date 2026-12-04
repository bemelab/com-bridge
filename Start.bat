@echo off
rem COM Bridge launcher: installs pyserial into pylib\ if missing, then opens the GUI
cd /d "%~dp0"
python -I -c "import sys; sys.path.insert(0, 'pylib'); import serial" 2>nul
if errorlevel 1 (
  echo Installing pyserial ^(pylib^)...
  python -m pip install --disable-pip-version-check --target "%~dp0pylib" pyserial
)
start "" pythonw -I "%~dp0com_bridge.pyw"
