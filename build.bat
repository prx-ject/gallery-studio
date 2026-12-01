@echo off
REM ---- Gallery Studio: build a single-file Windows exe ----
REM Requires Python 3.9+ on PATH. gallery-dl and instaloader are bundled into the exe.
REM Cyberdrop-DL is NOT bundled: install it separately and set its path in Settings.

python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt

set ICON=
if exist icon.ico set ICON=--icon icon.ico

pyinstaller --noconfirm --clean --onefile --windowed ^
  --name GalleryStudio %ICON% ^
  --collect-all customtkinter ^
  --collect-all gallery_dl ^
  --collect-all instaloader ^
  app.py

echo.
echo Done! Your exe is at: dist\GalleryStudio.exe
pause
