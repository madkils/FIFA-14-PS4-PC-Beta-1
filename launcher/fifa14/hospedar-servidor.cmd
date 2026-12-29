@echo off
rem FIFA 14 - PC: servidor online (amistosos e Ultimate Team) para jogar com amigos.
rem Quem hospeda deixa esta janela aberta enquanto os outros jogam. Os jogadores colocam o
rem endereco deste PC na aba ONLINE do launcher.
title Servidor online - FIFA 14 PC
cd /d "%~dp0"
if exist "dados\jogo-update" (set "BB_FIFA_GAME_DIR=%~dp0dados\jogo-update") else (set "BB_FIFA_GAME_DIR=%~dp0dados\jogo-base")
if not exist "dados" mkdir "dados"
set "BB_FUT_PROFILE=%~dp0dados\fut_profile.json"
echo.
echo  Servidor online do FIFA 14 PC
echo  -----------------------------
echo  Na mesma rede (casa): os amigos usam o IP deste PC (veja abaixo, "Endereco IPv4").
echo  Pela internet, mais facil: rede virtual (Radmin VPN, ZeroTier ou Hamachi); use o IP dela.
echo  Ou, sem rede virtual: libere no roteador (encaminhamento de portas) para este PC as portas
echo  TCP 3658 10041 10744 17502 40080 40443 42127 42230 e UDP 10000 17502, e passe o seu IP publico.
echo  Cada jogador (inclusive voce) tambem precisa receber UDP 3659 no proprio PC (partida P2P).
echo  Feche esta janela para desligar o servidor.
echo.
ipconfig | findstr /i "IPv4"
echo.
"%~dp0python\python.exe" -X utf8 -u "%~dp0tools\ufc3_server.py" --bind 0.0.0.0
echo.
echo  O servidor parou.
pause
