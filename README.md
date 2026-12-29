# FIFA 14 (PS4) no PC: port nativo

A sua cópia de PS4 do FIFA 14 rodando como um jogo de PC. **Sem emular o processador**: o código do jogo roda direto no seu PC.

**[Baixar a versão mais nova](../../releases)** · Windows 10/11 · [English below](#english)

> **O jogo não vem junto.** Você precisa da sua própria cópia de PS4 (CUSA00111).

## O que tem
- Resolução de 720p a 4K, MSAA e FPS em 60, 120, livre ou igual ao PS4
- Copa do Mundo 2014, com o update 1.05 (opcional)
- Online com os amigos e Ultimate Team, em um servidor que qualquer jogador pode hospedar
- Mods, com uma aba própria no launcher
- Opções gráficas dentro do menu do jogo, em português

## O que precisa
- Windows 10 (1803 ou mais novo) ou Windows 11, de 64 bits
- Intel de 4ª geração ou mais novo, ou AMD Ryzen (erro 24 = processador sem suporte)
- Placa com Vulkan 1.3 (GTX 900, RX 400 ou mais nova); 16 GB de RAM recomendados

## Como jogar
1. Baixe o zip em [Releases](../../releases) e extraia em uma pasta nova.
2. Abra o `FIFA14.exe` e escolha o seu jogo: pasta (`eboot.bin`), PKG ou ISO.
3. Clique em JOGAR. Para o online, leia o `COMO-JOGAR-ONLINE.txt`.

**Problema conhecido:** às vezes o jogo fecha sozinho (código 3). É só abrir de novo.

## Código fonte: compile você mesmo
Ficou com medo de vírus? Este é o código da **Beta 3.1**. Para montar o seu próprio pacote:

1. Instale o [MSYS2](https://www.msys2.org) em `C:\msys64`.
2. Baixe este repositório (**Code > Download ZIP**) e extraia.
3. Abra o `compilar.cmd`.

O pacote sai em `out/beta`. O script instala as ferramentas e baixa as bibliotecas em versões fixas. As chaves para abrir PKG vêm do shadPS4, e os certificados do online são gerados no seu PC. O seu arquivo não fica idêntico, byte a byte, ao publicado.

| Pasta | O que é |
|---|---|
| `src` | as funções do sistema do PS4, refeitas para o PC |
| `gpu` | o vídeo, derivado do shadPS4 |
| `scripts` | a preparação do jogo e os pacotes |
| `launcher/fifa14` | o launcher |
| `tools` | o servidor online e os mods |

## Créditos
- Base: [port de UFC 3](https://github.com/GNSB/UFC-3-PS4-PORT-LINUX-WINDOWS), de Gregori Sobrevía (GNSB). O leia-me original está em [README.UFC3.md](README.UFC3.md) e os colaboradores em [AUTHORS](AUTHORS).
- [SacredFire](https://github.com/T3CHNOLOG1C/SacredFire), [bbport](https://github.com/deadinside28/bloodborne_pc) e [shadPS4](https://github.com/shadps4-emu/shadPS4)
- Adaptação para o FIFA 14 (novembro de 2026): Matheus Walysson

Licença: **GPL-2.0-or-later** ([LICENSE](LICENSE)). Pode usar e modificar, mantendo os créditos e o código aberto.

Projeto de fã, sem ligação com a EA, a FIFA ou a Sony. As marcas são dos seus donos.

## English
Native PC port of FIFA 14 (PS4): the game's own code runs directly on your CPU. **The game is not included**; you need your own copy (CUSA00111).
Download it from [Releases](../../releases), extract it, open `FIFA14.exe` and choose your dump folder, PKG or ISO. Needs Windows 10 1803+ or 11, an Intel 4th gen or AMD Ryzen CPU and a Vulkan 1.3 graphics card.
**Build it yourself:** install [MSYS2](https://www.msys2.org) in `C:\msys64` and run `compilar.cmd`. The package is written to `out/beta`. This source is Beta 3.1.
Based on the [UFC 3 port](https://github.com/GNSB/UFC-3-PS4-PORT-LINUX-WINDOWS) by Gregori Sobrevía (GNSB), SacredFire, bbport and shadPS4. GPL-2.0-or-later. Not affiliated with EA, FIFA or Sony.
