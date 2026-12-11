@echo off
REM video-distill 一键安装（Windows）
REM 用法：install.bat [目标skills目录，默认 %USERPROFILE%\.workbuddy\skills]
setlocal enabledelayedexpansion

set "SCRIPT_DIR=%~dp0"
set "TARGET=%~1"
if "%TARGET%"=="" set "TARGET=%USERPROFILE%\.workbuddy\skills"
set "SKILL_NAME=video-distill"
set "DEST=%TARGET%\%SKILL_NAME%"

echo === video-distill install ===
echo Source: %SCRIPT_DIR%
echo Target: %DEST%

REM 找 Python 3.10+
set "PY="
for %%P in (py python) do (
  where %%P >nul 2>&1
  if !errorlevel! equ 0 (
    for /f "tokens=2 delims= " %%V in ('%%P --version 2^>^&1') do (
      for /f "tokens=1,2 delims=." %%a in ("%%V") do (
        if %%a GEQ 3 if %%b GEQ 10 set "PY=%%P"
      )
    )
  )
  if defined PY goto :foundpy
)
:foundpy
if "%PY%"=="" (
  echo [X] Python 3.10+ not found. Install from python.org first.
  exit /b 1
)
echo [OK] Python: %PY%
%PY% --version

REM 目标已存在则备份
if exist "%DEST%" (
  for /f "tokens=1-3 delims=/- " %%a in ('echo %date%') do set "STAMP=%%a%%b%%c"
  set "BK=%DEST%.backup-%STAMP%"
  echo [!] Target exists, backing up to: !BK!
  xcopy /E /I /Q /Y "%DEST%" "!BK!" >nul
)

REM 复制包（xcopy，排除备份与缓存）
if not exist "%TARGET%" mkdir "%TARGET%"
xcopy /E /I /Q /Y /EXCLUDE:%SCRIPT_DIR%bootstrap\win_exclude.txt "%SCRIPT_DIR%" "%DEST%" >nul

REM bootstrap 安装依赖
echo Installing dependencies...
%PY% "%DEST%\bootstrap\bootstrap.py"
if errorlevel 1 (
  echo [X] bootstrap failed
  exit /b 1
)

echo === Install done ===
echo Usage:
echo   %PY% "%DEST%\scripts\zw_summary.py" "VIDEO_URL"
echo   %PY% "%DEST%\bootstrap\bootstrap.py" --check
endlocal
