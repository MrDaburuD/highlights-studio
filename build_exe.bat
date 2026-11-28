@echo off
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller
python -m PyInstaller --noconsole --onefile --name HighlightsStudio scripts\highlight_app.pyw
echo.
echo Done: dist\HighlightsStudio.exe
pause
