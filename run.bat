@echo off
REM ===========================================================================
REM  AI-Powered Smart Parking and Toll Management System - one-click setup + run
REM  Double-click this file on any Windows laptop. It runs the steps one by one:
REM    1. check Python (offers to install Python 3.12 if it is missing)   2. create a private environment (.venv)
REM    3. install packages   4. optional OCR (asked once)   5. optional self-test   6. start the app
REM  The first run downloads the packages (a few minutes). Later runs skip everything that is done,
REM  so the app starts in a few seconds.
REM    run.bat              normal start
REM    run.bat --test       also run the self-test (1-2 minutes) before starting
REM    run.bat --check      install + self-test, do not start the app, no questions
REM    run.bat --reinstall  force the packages to be installed again
REM ===========================================================================
setlocal EnableExtensions
cd /d "%~dp0"
title SmartPark ^& Toll - setup and run
set "CHECK_ONLY="
set "RUN_TESTS="
set "REINSTALL="
if /i "%~1"=="--check" set "CHECK_ONLY=1"
if /i "%~1"=="--check" set "RUN_TESTS=1"
if /i "%~1"=="--test" set "RUN_TESTS=1"
if /i "%~1"=="--reinstall" set "REINSTALL=1"

echo.
echo ============================================================
echo   AI-Powered Smart Parking and Toll Management System
echo   Project folder: %CD%
echo ============================================================

REM ---------------------------------------------------------------- step 1
echo.
echo [Step 1/6] Checking that Python 3.10 or newer is installed...
call :detect_python
if not defined PY goto :install_python
:python_ok
for /f "delims=" %%v in ('%PY% --version 2^>^&1') do echo            Found %%v
echo            OK

REM ---------------------------------------------------------------- step 2
echo.
echo [Step 2/6] Preparing the project's private Python environment (.venv)...
set "VPY=%CD%\.venv\Scripts\python.exe"
if exist "%VPY%" (
    "%VPY%" -c "import sys" >nul 2>nul
    if errorlevel 1 (
        echo            Existing .venv was copied from another laptop and does not work here - recreating it...
        rmdir /s /q ".venv"
    )
)
if not exist "%VPY%" (
    %PY% -m venv .venv
    if errorlevel 1 goto :fail
    echo            Created .venv
) else (
    echo            .venv already exists - reusing it
)

REM ---------------------------------------------------------------- step 3
echo.
echo [Step 3/6] Required packages...
REM A copy of requirements.txt is stored in .venv after a successful install. If it is identical to the
REM current file, nothing has changed and the (slow) pip check is skipped.
set "REQ_STAMP=%CD%\.venv\requirements.installed.txt"
set "NEED_INSTALL=1"
if defined REINSTALL goto :packages
if not exist "%REQ_STAMP%" goto :packages
fc /b requirements.txt "%REQ_STAMP%" >nul 2>nul
if not errorlevel 1 set "NEED_INSTALL="
:packages
if not defined NEED_INSTALL (
    echo            Already installed - skipping. Use run.bat --reinstall to force a reinstall.
) else (
    echo            Installing - the first time takes a few minutes and needs internet...
    "%VPY%" -m pip install -r requirements.txt --quiet --disable-pip-version-check
    if errorlevel 1 goto :fail
    "%VPY%" -c "import streamlit, pandas, numpy, plotly, sklearn; print('           Installed: streamlit', streamlit.__version__, '| pandas', pandas.__version__, '| scikit-learn', sklearn.__version__)"
    if errorlevel 1 goto :fail
    copy /y requirements.txt "%REQ_STAMP%" >nul
)

REM ---------------------------------------------------------------- step 4
echo.
echo [Step 4/6] Optional: number-plate OCR (EasyOCR, large download about 1 GB)
if exist ".venv\ocr_asked" (
    echo            Already decided on an earlier run - skipping. To install it later, run:
    echo            .venv\Scripts\python.exe -m pip install easyocr opencv-python-headless
) else if defined CHECK_ONLY (
    echo            Skipped in --check mode. The app works without OCR - plates are typed manually.
) else (
    choice /C YN /N /T 10 /D N /M "           Install OCR now? Asked only once. [Y/N] (default N in 10 s): "
    if errorlevel 2 (
        echo            Skipped. The app works without OCR - plates are typed manually.
    ) else (
        "%VPY%" -m pip install easyocr opencv-python-headless --disable-pip-version-check
        if errorlevel 1 echo            OCR install failed - continuing without it.
    )
    echo asked> ".venv\ocr_asked"
)

REM ---------------------------------------------------------------- step 5
echo.
echo [Step 5/6] Optional: self-test of the whole workflow
if defined RUN_TESTS goto :runtests
echo            Skipped. Run it with:  run.bat --test   (takes 1-2 minutes)
goto :afterTests
:runtests
echo            Running the self-test (1-2 minutes)...
set "PYTHONIOENCODING=utf-8"
"%VPY%" -W ignore tests\test_workflow.py
if errorlevel 1 (
    echo.
    echo            Some tests FAILED - see the messages above.
    if defined CHECK_ONLY goto :fail
    pause
) else (
    echo            All tests passed.
)
:afterTests

if defined CHECK_ONLY (
    echo.
    echo Check complete: everything is installed and working. Start the app with run.bat
    goto :end
)

REM ---------------------------------------------------------------- step 6
echo.
echo [Step 6/6] Starting the app...
echo            It opens in your browser at http://localhost:8501
echo            (if that port is busy, Streamlit uses the next one and prints the address below).
echo            To STOP the app: close this window or press Ctrl+C.
echo            Real SMS: start the SMS gateway app on your phone, then check the
echo            Admin Panel - SMS outbox (the phone address may differ on a new Wi-Fi).
echo.
"%VPY%" -m streamlit run app.py
goto :end

REM ---------------------------------------------------------------- errors
REM ---------------------------------------------------------------- automatic Python install
:install_python
echo            Python 3.10 or newer was not found on this laptop.
if defined CHECK_ONLY goto :nopython
echo.
echo            run.bat can install Python 3.12 for you now: about 25 MB, needs internet,
echo            installs for this Windows user only - no administrator rights needed.
echo            Saying Y accepts the Python license and the Windows Package Manager terms.
choice /C YN /N /M "           Install Python 3.12 automatically now? [Y/N]: "
if errorlevel 2 goto :nopython
where winget >nul 2>nul
if errorlevel 1 goto :install_direct
echo            Installing with winget - Windows Package Manager...
winget install --exact --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
call :detect_python
if defined PY goto :python_installed
echo            winget could not finish the install - trying the official python.org installer instead...

:install_direct
set "PYURL=https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
if /i "%PROCESSOR_ARCHITECTURE%"=="x86" set "PYURL=https://www.python.org/ftp/python/3.12.10/python-3.12.10.exe"
set "PYINST=%TEMP%\python-3.12.10-installer.exe"
echo            Downloading the official installer from python.org...
powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol = 'Tls12'; Invoke-WebRequest -UseBasicParsing -Uri '%PYURL%' -OutFile '%PYINST%'"
if errorlevel 1 goto :install_failed
echo            Running the Python installer silently - this takes 1-2 minutes...
"%PYINST%" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_test=0
if errorlevel 1 goto :install_failed
del "%PYINST%" >nul 2>nul
call :detect_python
if not defined PY goto :install_restart

:python_installed
echo            Python installed successfully.
goto :python_ok

:install_restart
echo.
echo  Python was installed, but this window cannot see it yet.
echo  Close this window and double-click run.bat again - setup will continue from there.
goto :failpause

:install_failed
echo.
echo  Automatic Python install did not work - no internet, or it was blocked on this laptop.
goto :nopython

REM ---------------------------------------------------------------- find a working Python 3.10+
REM Sets PY to a working interpreter, or leaves it empty. It skips the Microsoft Store "python"
REM shortcut (which is not real Python) and also finds a Python installed a moment ago, before
REM this window's PATH knows about it.
:detect_python
set "PY="
set "VERCHECK=import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
where py >nul 2>nul && py -3 -c "%VERCHECK%" >nul 2>nul && set "PY=py -3"
if defined PY goto :eof
where python >nul 2>nul && python -c "%VERCHECK%" >nul 2>nul && set "PY=python"
if defined PY goto :eof
for %%p in ("%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%LOCALAPPDATA%\Programs\Python\Launcher\py.exe" "%ProgramFiles%\Python312\python.exe") do (
    if not defined PY if exist %%p (
        %%p -c "%VERCHECK%" >nul 2>nul && set PY="%%~p"
    )
)
goto :eof

:nopython
echo.
echo  Python 3.10 or newer is needed. To install it by hand:
echo  1. Download Python 3.12 from https://www.python.org/downloads/
echo  2. In the installer, TICK "Add python.exe to PATH", then click Install Now.
echo  3. Close this window and double-click run.bat again.
goto :failpause

:fail
echo.
echo  ERROR: the step above failed. Check the internet connection and the messages above,
echo  then run this file again (finished steps are reused).
:failpause
if not defined CHECK_ONLY pause
endlocal
exit /b 1

:end
endlocal
exit /b 0
