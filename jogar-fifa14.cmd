@echo off
rem fifa14: prepara e roda o FIFA 14 (build MSYS2). Log em out\fifa14\run-*.log
rem Para limitar o tempo de teste: set BB_TIMEOUT=120 antes de rodar.
setlocal
cd /d "%~dp0"
if not defined MSYS2_ROOT set "MSYS2_ROOT=C:\msys64"
set "MSYSTEM=CLANG64"
set "CHERE_INVOKING=1"
rem Tela cheia sem bordas por padrao. Para janela: set BB_FULLSCREEN=0 antes de rodar
rem (tamanho da janela: set BB_WINDOW_SIZE=1600x900).
if not defined BB_FULLSCREEN set "BB_FULLSCREEN=1"
"%MSYS2_ROOT%\usr\bin\bash.exe" -lc "bash scripts/windows/run-fifa14.sh"
echo.
echo Jogo encerrado. Log: out\fifa14\ (arquivo run-*.log mais recente)
pause
