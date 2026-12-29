@echo off
cd /d "%~dp0"
py -m pip install pyinstaller pystray pillow hidapi websockets || goto :fail
py -m PyInstaller --noconfirm --clean --onefile --noconsole --name JoyDance --icon app.ico --hidden-import pystray._win32 gui.pyw || goto :fail
echo Done. Your app is dist\JoyDance.exe
pause
exit /b 0
:fail
echo Build failed. See the messages above.
pause
exit /b 1
