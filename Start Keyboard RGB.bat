@echo off
setlocal enabledelayedexpansion

set "SCRIPT=%~dp0keyboard_rgb.py"

if exist "%SystemRoot%\pyw.exe" (
    start "" "%SystemRoot%\pyw.exe" "%SCRIPT%" %*
    exit /b 0
)

for /f "delims=" %%P in ('where pythonw 2^>nul ^| findstr /I /V "\\WindowsApps\\"') do (
    start "" "%%~P" "%SCRIPT%" %*
    exit /b 0
)

for /f "delims=" %%P in ('where pyw 2^>nul ^| findstr /I /V "\\WindowsApps\\"') do (
    start "" "%%~P" "%SCRIPT%" %*
    exit /b 0
)

for /d %%D in ("%LocalAppData%\Programs\Python\Python3*") do (
    if exist "%%~D\pythonw.exe" (
        start "" "%%~D\pythonw.exe" "%SCRIPT%" %*
        exit /b 0
    )
)

for /d %%D in ("%ProgramFiles%\Python3*") do (
    if exist "%%~D\pythonw.exe" (
        start "" "%%~D\pythonw.exe" "%SCRIPT%" %*
        exit /b 0
    )
)

for /d %%D in ("%ProgramFiles(x86)%\Python3*") do (
    if exist "%%~D\pythonw.exe" (
        start "" "%%~D\pythonw.exe" "%SCRIPT%" %*
        exit /b 0
    )
)

for /f "delims=" %%P in ('where python 2^>nul ^| findstr /I /V "\\WindowsApps\\"') do (
    start "" "%%~P" "%SCRIPT%" %*
    exit /b 0
)

echo Python 3 with pythonw.exe was not found on this PC.
echo Install Python 3 from https://www.python.org/downloads/ ^(enable "Add python.exe to PATH" and "tcl/tk"^).
pause
exit /b 1
