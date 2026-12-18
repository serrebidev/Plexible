@echo off
rem DisableDelayedExpansion: with it on, "!" in a folder name is dropped.
setlocal EnableExtensions DisableDelayedExpansion

set "INSTALL_DIR=%~1"
set "STAGING_DIR=%~2"
set "BACKUP_DIR=%~3"
set "EXE_NAME=%~4"
set "PID=%~5"

rem Full paths: another find.exe first on PATH (Git has one) broke the wait below.
set "SYS=%SystemRoot%\System32"

if "%INSTALL_DIR%"=="" exit /b 2
if "%STAGING_DIR%"=="" exit /b 2
if "%BACKUP_DIR%"=="" exit /b 2
if "%EXE_NAME%"=="" exit /b 2

if not exist "%STAGING_DIR%\%EXE_NAME%" exit /b 3
if not exist "%STAGING_DIR%\_internal" exit /b 3
if not exist "%INSTALL_DIR%" exit /b 3

if "%PID%"=="" goto :install
set /a TRIES=0
:wait_loop
"%SYS%\tasklist.exe" /fi "PID eq %PID%" /nh | "%SYS%\find.exe" " %PID% " >nul
if errorlevel 1 goto :install
set /a TRIES+=1
rem Still running after a minute: leave the installed version alone.
if %TRIES% GEQ 60 exit /b 6
rem ping, not timeout: timeout fails when there is no console input.
"%SYS%\ping.exe" -n 2 127.0.0.1 >nul
goto :wait_loop

:install
rem Only the program file and _internal belong to Plexible. Anything else in
rem this folder is the user's: config.json, or files next to a portable copy.
if exist "%BACKUP_DIR%" rd /s /q "%BACKUP_DIR%"
mkdir "%BACKUP_DIR%" >nul 2>&1
"%SYS%\robocopy.exe" "%INSTALL_DIR%" "%BACKUP_DIR%" "%EXE_NAME%" /R:2 /W:2 /NFL /NDL /NJH /NJS
if errorlevel 8 goto :backup_failed
if not exist "%INSTALL_DIR%\_internal" goto :copy_new
"%SYS%\robocopy.exe" "%INSTALL_DIR%\_internal" "%BACKUP_DIR%\_internal" /MIR /R:2 /W:2 /NFL /NDL /NJH /NJS
if errorlevel 8 goto :backup_failed

:copy_new
rem /IS /IT: copy files that look unchanged too; robocopy compares only size and time.
"%SYS%\robocopy.exe" "%STAGING_DIR%\_internal" "%INSTALL_DIR%\_internal" /MIR /IS /IT /R:2 /W:2 /NFL /NDL /NJH /NJS
if errorlevel 8 goto :rollback
"%SYS%\robocopy.exe" "%STAGING_DIR%" "%INSTALL_DIR%" /XF config.json /IS /IT /R:2 /W:2 /NFL /NDL /NJH /NJS
if errorlevel 8 goto :rollback

start "" "%INSTALL_DIR%\%EXE_NAME%"
exit /b 0

:backup_failed
start "" "%INSTALL_DIR%\%EXE_NAME%"
exit /b 4

:rollback
"%SYS%\robocopy.exe" "%BACKUP_DIR%\_internal" "%INSTALL_DIR%\_internal" /MIR /IS /IT /R:2 /W:2 /NFL /NDL /NJH /NJS
"%SYS%\robocopy.exe" "%BACKUP_DIR%" "%INSTALL_DIR%" /IS /IT /R:2 /W:2 /NFL /NDL /NJH /NJS
start "" "%INSTALL_DIR%\%EXE_NAME%"
exit /b 5
