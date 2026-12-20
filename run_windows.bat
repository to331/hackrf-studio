@echo off
REM Starts HackRF Studio. Add  --sim  to start straight into the simulator.
setlocal
cd /d "%~dp0"
for %%P in ("%USERPROFILE%\miniforge3" "%LOCALAPPDATA%\miniforge3" "%ProgramData%\miniforge3" "%USERPROFILE%\mambaforge" "%USERPROFILE%\miniconda3" "%USERPROFILE%\anaconda3" "%ProgramData%\radioconda" "%USERPROFILE%\radioconda") do (
    if exist "%%~P\condabin\conda.bat" ( set "CONDA_BAT=%%~P\condabin\conda.bat" & goto :found )
)
set "CONDA_BAT=conda"
:found
call "%CONDA_BAT%" activate hackrf-studio || ( echo Run setup_windows.bat first. & pause & exit /b 1 )
python tools\fix_qt_dll_conflict.py -q
python -m hackrf_studio %*
if errorlevel 1 pause
