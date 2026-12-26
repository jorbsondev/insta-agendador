@echo off
chcp 65001 >nul
title Insta Agendador
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  echo Ambiente nao instalado. Siga "Execucao local sem Docker" no README.md.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m scripts.local %*
if errorlevel 1 pause
