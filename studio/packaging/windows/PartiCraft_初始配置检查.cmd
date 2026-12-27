@echo off
setlocal
set "PARTICRAFT_APP=%~dp0PartiCraft.exe"
if not exist "%PARTICRAFT_APP%" exit /b 1
start "" /D "%~dp0." "%PARTICRAFT_APP%" --preview-setup %*
exit /b %errorlevel%
