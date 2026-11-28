@echo off
setlocal EnableExtensions DisableDelayedExpansion
call "%~dp0Linkgent.cmd" --stop %*
exit /b %errorlevel%
