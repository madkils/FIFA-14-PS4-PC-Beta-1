@echo off
rem Compila o port do zero. Precisa do MSYS2 (https://www.msys2.org) em C:\msys64.
if not exist C:\msys64\usr\bin\bash.exe (echo Instale o MSYS2 em C:\msys64: https://www.msys2.org & pause & exit /b 1)
cd /d "%~dp0"
set MSYSTEM=CLANG64
set CHERE_INVOKING=1
set "FONTE=%cd%"
C:\msys64\usr\bin\bash.exe -lc "cd -- \"$(cygpath -u \"$FONTE\")\" && bash scripts/windows/compilar-fifa14.sh"
set r=%errorlevel%
pause
exit /b %r%
