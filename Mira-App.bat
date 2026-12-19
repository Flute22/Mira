@echo off
rem Double-click to open Mira in your browser. Close this window to stop it.
cd /d "%~dp0"
rem Temporary files and FFmpeg stay on the same drive as Mira.
set "TEMP=%~d0\Tools\tmp"
set "TMP=%~d0\Tools\tmp"
if not exist "%TEMP%" mkdir "%TEMP%"
if exist "%~d0\Tools\ffmpeg\bin\ffmpeg.exe" set "PATH=%~d0\Tools\ffmpeg\bin;%PATH%"
".venv\Scripts\python.exe" -m mira.web
pause
