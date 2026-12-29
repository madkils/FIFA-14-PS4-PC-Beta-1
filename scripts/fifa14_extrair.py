#!/usr/bin/env python3
"""fifa14: tira arquivos de dentro dos .big do jogo, para criar mods.

    python fifa14_extrair.py <pasta do jogo> <parte do nome> [<pasta de saída>]

Exemplos (no pacote: python\\python.exe scripts\\fifa14_extrair.py ...):
    fifa14_extrair.py "D:\\FIFA 14\\CUSA00111" kit_10_          uniformes do Manchester City (id 10)
    fifa14_extrair.py "D:\\FIFA 14\\CUSA00111" ball_32           a bola 32
    fifa14_extrair.py "D:\\FIFA 14\\CUSA00111" fifa_ng_db        o banco de dados (times, jogadores)
    fifa14_extrair.py "D:\\FIFA 14\\CUSA00111" --lista crest_1   só lista, não extrai

Os arquivos saem já descompactados, em <pasta de saída>\\data\\... (padrão: a pasta "extraido"),
no mesmo caminho que têm no jogo. Para virar um mod: edite, apague o que não mudou e coloque a
pasta "data" dentro de mods\\<nome do mod> (ou num .zip e use "Adicionar mod (.zip)" no launcher).
Com o update da Copa, extraia também da pasta do update: o arquivo dele vale mais.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fifa14_wc_stadiums import big_entries, chunkzip_decode  # noqa: E402


def main(argv):
    listing = '--lista' in argv
    args = [a for a in argv if a != '--lista']
    if len(args) < 2:
        print(__doc__)
        return 2
    game, part = Path(args[0]), args[1].lower().replace('\\', '/')
    out = Path(args[2]) if len(args) > 2 else Path('extraido')
    bigs = sorted(game.glob('*.big'))
    if not bigs:
        print(f'Nenhum .big em {game}: escolha a pasta do jogo (a que tem eboot.bin e os data_*.big).')
        return 2
    found = 0
    for big in bigs:
        try:
            entries = big_entries(big)
        except Exception:
            continue
        with open(big, 'rb') as f:
            for name, (off, size, _) in sorted(entries.items()):
                if part not in name.lower():
                    continue
                found += 1
                if listing:
                    print(f'{big.name}: {name} ({size} bytes)')
                    continue
                f.seek(off)
                data = chunkzip_decode(f.read(size))
                target = out / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                print(f'{name}  ({len(data)} bytes, de {big.name})')
    print(f'{found} arquivo(s)' + ('' if listing or not found else f' em {out.resolve()}'))
    return 0 if found else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
