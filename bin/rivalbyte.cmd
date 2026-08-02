@echo off
setlocal
cd /d "%~dp0.."

if "%~1"=="doctor" goto doctor
if "%~1"=="run" goto run
if "%~1"=="test" goto test
if "%~1"=="match" goto match
goto usage

:doctor
where python3 >nul 2>nul || (
    echo Missing required runtime: python3 1>&2
    exit /b 1
)
if not exist bot.json (
    echo bot.json is missing 1>&2
    exit /b 1
)
echo RivalByte python starter environment is ready.
exit /b 0

:run
python3 -I bot.py
exit /b %errorlevel%

:test
python3 -m unittest discover -v
exit /b %errorlevel%

:match
if not "%~2"=="baseline" goto usage
if not defined RIVALBYTE_LOCAL_RUNNER set "RIVALBYTE_LOCAL_RUNNER=codesports"
where "%RIVALBYTE_LOCAL_RUNNER%" >nul 2>nul || (
    echo The RivalByte local runner was not found. 1>&2
    echo Install codesports or set RIVALBYTE_LOCAL_RUNNER to its path. 1>&2
    exit /b 1
)
if not defined RIVALBYTE_MATCH_OUTPUT set "RIVALBYTE_MATCH_OUTPUT=%cd%\codesports-run"
"%RIVALBYTE_LOCAL_RUNNER%" run --game texas-holdem --bot "python3 -I bot.py" --bot "python3 -I bot.py" --mirrored --out "%RIVALBYTE_MATCH_OUTPUT%"
exit /b %errorlevel%

:usage
echo Usage: bin\rivalbyte.cmd {doctor^|run^|test^|match baseline}
exit /b 2
