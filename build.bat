@echo off
setlocal enabledelayedexpansion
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

cl /nologo /std:c++20 /EHsc /O2 /W4 /permissive- /MD ^
   /DUNICODE /D_UNICODE /DNOMINMAX /DWIN32_LEAN_AND_MEAN ^
   /I "third_party\imgui" /I "third_party\imgui\backends" ^
   src\main.cpp ^
   third_party\imgui\imgui.cpp ^
   third_party\imgui\imgui_draw.cpp ^
   third_party\imgui\imgui_tables.cpp ^
   third_party\imgui\imgui_widgets.cpp ^
   third_party\imgui\backends\imgui_impl_dx11.cpp ^
   third_party\imgui\backends\imgui_impl_win32.cpp ^
   /Fe:plate.exe ^
   /link /SUBSYSTEM:WINDOWS d3d11.lib dxgi.lib dwmapi.lib psapi.lib user32.lib shell32.lib ole32.lib winmm.lib
if errorlevel 1 exit /b 1

del *.obj >nul 2>nul
echo.
echo built plate.exe
