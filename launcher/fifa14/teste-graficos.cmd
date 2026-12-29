@echo off
rem FIFA 14 PC - teste de glitches graficos (HUD, menu, placas piscando).
rem Abre o launcher normalmente; com o jogo aberto, aperte 0-4 AQUI nesta janela
rem para desligar grupos de otimizacoes da placa de video. Vale na hora (1/4 de segundo).
setlocal
cd /d "%~dp0"
if not exist dados mkdir dados
set "BB_TOGGLE_FILE=%~dp0dados\teste-graficos.txt"
> "%BB_TOGGLE_FILE%" echo 0
start "" "%~dp0FIFA14.exe"

:menu
cls
echo ==========================================================
echo  FIFA 14 PC - TESTE DE GLITCH GRAFICO
echo ==========================================================
echo  Jogue normalmente. Quando o glitch aparecer, aperte um
echo  numero AQUI e jogue uns 2 minutos vendo se ele some.
echo.
echo   0 = normal (nada desligado)
echo   1 = teste A (texturas)
echo   2 = teste B (preparo dos desenhos)
echo   3 = teste C (memoria e envios)
echo   4 = teste D (A+B+C juntos, pode ficar mais lento)
echo   S = sair desta janela (o jogo volta ao normal no proximo inicio)
echo.
echo  Atual:
type "%BB_TOGGLE_FILE%"
echo.
echo  Depois mande o log (dados\logs\jogo-*.log mais novo) e diga
echo  qual numero fez o glitch sumir (ou se nenhum fez).
choice /c 01234S /n /m "Escolha: "
if errorlevel 6 goto fim
if errorlevel 5 (> "%BB_TOGGLE_FILE%" echo 52975201058276& goto menu)
if errorlevel 4 (> "%BB_TOGGLE_FILE%" echo 674116& goto menu)
if errorlevel 3 (> "%BB_TOGGLE_FILE%" echo 17763984748544& goto menu)
if errorlevel 2 (> "%BB_TOGGLE_FILE%" echo 35211215635616& goto menu)
> "%BB_TOGGLE_FILE%" echo 0
goto menu
:fim
endlocal
