@echo off
setlocal
cd /d "%~dp0"

set "VCVARS=C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
if not exist "%VCVARS%" set "VCVARS=C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"
if not exist "%VCVARS%" (
    echo no vcvars64.bat found - install VS2022 with the C++ workload
    exit /b 1
)
call "%VCVARS%" >nul

if not exist "third_party\imgui\imgui.cpp" (
    echo third_party\imgui missing - run: git clone --depth 1 --branch v1.91.5 https://github.com/ocornut/imgui third_party\imgui
    exit /b 1
)

set "OUT=dist\plate"
if exist "dist" rmdir /s /q "dist"
mkdir "%OUT%" >nul 2>nul

echo [1/3] building a self-contained release - static CRT, no redistributable...
cl /nologo /std:c++20 /EHsc /O2 /MT /W4 /permissive- ^
   /DUNICODE /D_UNICODE /DNOMINMAX /DWIN32_LEAN_AND_MEAN /DNDEBUG ^
   /I "third_party\imgui" /I "third_party\imgui\backends" ^
   src\main.cpp ^
   third_party\imgui\imgui.cpp ^
   third_party\imgui\imgui_draw.cpp ^
   third_party\imgui\imgui_tables.cpp ^
   third_party\imgui\imgui_widgets.cpp ^
   third_party\imgui\backends\imgui_impl_dx11.cpp ^
   third_party\imgui\backends\imgui_impl_win32.cpp ^
   /Fe:"%OUT%\plate.exe" ^
   /link /SUBSYSTEM:WINDOWS d3d11.lib dxgi.lib dwmapi.lib psapi.lib user32.lib shell32.lib ole32.lib winmm.lib
if errorlevel 1 (
    echo build failed
    exit /b 1
)
del *.obj >nul 2>nul

echo [2/3] offsets, docs, launcher...
copy /y "offsets.cfg" "%OUT%\offsets.cfg" >nul
copy /y "dist_readme.txt" "%OUT%\README.txt" >nul
copy /y "dist_run.bat" "%OUT%\run.bat" >nul
copy /y "LICENSE" "%OUT%\LICENSE.txt" >nul
if exist "third_party\imgui\LICENSE.txt" copy /y "third_party\imgui\LICENSE.txt" "%OUT%\LICENSE-imgui.txt" >nul

echo [3/3] zipping...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\plate\*' -DestinationPath 'dist\plate.zip' -Force"
if errorlevel 1 (
    echo zip failed - the folder dist\plate is still complete and shippable
    exit /b 1
)

for %%F in ("%OUT%\plate.exe") do echo.
for %%F in ("dist\plate.zip") do echo dist\plate.zip   %%~zF bytes
echo.
echo send the zip. they extract it, start cs2 in fullscreen-windowed, run run.bat.
