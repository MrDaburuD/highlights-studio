@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul && (start "" pythonw "scripts\highlight_app.pyw" & exit /b)
where pyw >nul 2>nul && (start "" pyw "scripts\highlight_app.pyw" & exit /b)
echo Python was not found in PATH.
echo Install Python from python.org and tick "Add python.exe to PATH".
pause
