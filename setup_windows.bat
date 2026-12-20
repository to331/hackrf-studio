@echo off
REM One-time setup: creates (or updates) the "hackrf-studio" conda environment.
REM Run this from the Miniforge Prompt, or double-click it after installing Miniforge.
setlocal
cd /d "%~dp0"
call :find_conda || goto :noconda
call "%CONDA_BAT%" env list | findstr /b /c:"hackrf-studio " >nul
if %errorlevel%==0 (
    echo Updating existing hackrf-studio environment...
    call "%CONDA_BAT%" env update -n hackrf-studio -f environment.yml --prune
) else (
    echo Creating hackrf-studio environment. This downloads ~500 MB and takes a few minutes...
    call "%CONDA_BAT%" env create -f environment.yml
)
if errorlevel 1 ( echo. & echo Setup failed. See the messages above. & pause & exit /b 1 )
call "%CONDA_BAT%" run -n hackrf-studio python tools\fix_qt_dll_conflict.py
echo.
echo Checking for a HackRF...
call "%CONDA_BAT%" run -n hackrf-studio hackrf_info
echo.
echo Setup finished. Double-click run_windows.bat to start HackRF Studio.
pause
exit /b 0

:find_conda
for %%P in ("%USERPROFILE%\miniforge3" "%LOCALAPPDATA%\miniforge3" "%ProgramData%\miniforge3" "%USERPROFILE%\mambaforge" "%USERPROFILE%\miniconda3" "%USERPROFILE%\anaconda3" "%ProgramData%\radioconda" "%USERPROFILE%\radioconda") do (
    if exist "%%~P\condabin\conda.bat" ( set "CONDA_BAT=%%~P\condabin\conda.bat" & exit /b 0 )
)
where conda >nul 2>nul && ( set "CONDA_BAT=conda" & exit /b 0 )
exit /b 1

:noconda
echo Could not find conda. Install Miniforge first:
echo   https://github.com/conda-forge/miniforge/releases/latest  (Miniforge3-Windows-x86_64.exe)
pause
exit /b 1
