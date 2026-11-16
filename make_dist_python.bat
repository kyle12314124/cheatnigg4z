@echo off
setlocal
cd /d "%~dp0"

set "OUT=dist\plate_python"
if not exist "dist" mkdir "dist" >nul 2>nul
if exist "%OUT%" rmdir /s /q "%OUT%"
mkdir "%OUT%" >nul 2>nul
mkdir "%OUT%\platecore" >nul 2>nul

echo [1/3] copying the python build...
copy /y "python\plate.py"      "%OUT%\plate.py"      >nul
copy /y "python\run.bat"       "%OUT%\run.bat"       >nul
copy /y "python\README.md"     "%OUT%\README.md"     >nul
copy /y "offsets.cfg"          "%OUT%\offsets.cfg"   >nul
if exist "LICENSE" copy /y "LICENSE" "%OUT%\LICENSE.txt" >nul

echo [2/3] copying the package...
for %%F in (python\platecore\*.py) do copy /y "%%F" "%OUT%\platecore\%%~nxF" >nul

if not exist "%OUT%\plate.py" (
    echo python sources missing - python\plate.py not found
    exit /b 1
)
if not exist "%OUT%\platecore\game.py" (
    echo package missing - python\platecore\game.py not found
    exit /b 1
)

echo [3/3] zipping...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\plate_python\*' -DestinationPath 'dist\plate_python.zip' -Force"
if errorlevel 1 (
    echo zip failed - the folder dist\plate_python is still complete and shippable
    exit /b 1
)

echo.
for %%F in ("dist\plate_python.zip") do echo dist\plate_python.zip   %%~zF bytes
echo.
echo send the zip. they install python 3, extract it, start cs2 in fullscreen-windowed, run run.bat.
