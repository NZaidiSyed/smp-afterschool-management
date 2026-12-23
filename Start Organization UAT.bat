@echo off
cd /d "%~dp0"
set "PYTHON=%USERPROFILE%\.smp-staff-attendance-uat\venv\Scripts\python.exe"
if exist "%PYTHON%" (
  "%PYTHON%" run_org_uat.py
) else (
  py run_org_uat.py
)
if errorlevel 1 pause
