@echo off
setlocal
echo === Building NetForge ===
echo.

:: Build from this checkout's own folder with its own virtual environment,
:: never the system Python. The venv's interpreter is called by full path
:: (not via activate.bat) so a missing, half-made or copied venv cannot
:: silently fall through to another environment.
cd /d "%~dp0"
set "VENV_DIR=%~dp0venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

if exist "%VENV_PY%" goto venv_found
echo ERROR: No virtual environment found at "%VENV_DIR%".
echo Create it, then run build.bat again:
echo     python -m venv venv
goto fail

:venv_found
"%VENV_PY%" -c "import sys; sys.exit(0 if sys.prefix != sys.base_prefix else 1)"
if not errorlevel 1 goto venv_ok
echo ERROR: The virtual environment at "%VENV_DIR%" does not work.
echo Delete the venv folder, recreate it, then run build.bat again:
echo     python -m venv venv
goto fail

:venv_ok
set "PATH=%VENV_DIR%\Scripts;%PATH%"

:: Install build dependencies if needed
"%VENV_PY%" -m pip install -r requirements.txt -r requirements-dev.txt --quiet
if not errorlevel 1 goto deps_ok
echo ERROR: Installing the build dependencies failed - see the output above.
goto fail

:deps_ok
:: Extract version from netforge package
for /f "tokens=2 delims==" %%v in ('findstr /R "^VERSION" netforge\__init__.py') do (
    set "VER=%%~v"
)
set "VER=%VER: =%"
set "VER=%VER:"=%"
echo Version: %VER%

:: Run PyInstaller with the spec file
"%VENV_PY%" -m PyInstaller NetForge.spec --noconfirm --clean

echo.
if exist "dist\NetForge.exe" (
    move "dist\NetForge.exe" "dist\NetForge_v%VER%.exe" >nul
    echo BUILD SUCCEEDED
    echo Output: dist\NetForge_v%VER%.exe
) else if exist "dist\NetForge\NetForge.exe" (
    move "dist\NetForge\NetForge.exe" "dist\NetForge\NetForge_v%VER%.exe" >nul
    echo BUILD SUCCEEDED
    echo Output: dist\NetForge\NetForge_v%VER%.exe
) else (
    echo BUILD FAILED - check output above for errors
)
pause
exit /b 0

:fail
echo.
echo BUILD FAILED
pause
exit /b 1
