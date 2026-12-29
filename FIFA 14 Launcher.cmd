@echo off
rem fifa14: abre o launcher (opcoes de tela, versao do jogo e taxa de quadros).
cd /d "%~dp0"
start "" powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0launcher\fifa14-launcher.ps1"
