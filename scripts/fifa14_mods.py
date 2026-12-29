#!/usr/bin/env python3
"""fifa14: mods - files that replace entries of the game's BIG archives.

    python fifa14_mods.py <run folder> <mods folder> [--off]

--off (the launcher's MODS switch off): every archive goes back to the game's original.

A mod is a folder inside <mods folder> holding files at the path the game uses inside its
archives, e.g. mods/placar-laliga/data/ui/game/overlays/overlay_9002.big. Mods are applied in
name order (a later one wins). Folders starting with "_" or "." are ignored (disabled).

The game reads these entries from the BIG files only (a loose file in the game folder is not
looked at), so each archive holding a replaced entry gets a copy of its own in the run folder:
everything goes into data_patch.big, which the game ships empty and reads before every other
archive (tested: an entry there replaces the one in data_front_end.big). So a mod never needs a
copy of the big archives; data_patch.big is rebuilt from the enabled mods (scripts/fifa14_bigpack.py)
and the game's empty one comes back when no mod is on. The dump is never written to.

A stamp (.mods-state) records what was applied, so nothing is rebuilt when nothing changed.
"""
import hashlib
import json
import os
import shutil
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fifa14_wc_stadiums import big_entries, chunkzip_encode  # noqa: E402

STATE = '.mods-state'


def enabled(mods):
    if not mods.is_dir():
        return []
    return sorted(p for p in mods.iterdir() if p.is_dir() and p.name[0] not in '._')


def collect(mods):
    """{entry path: file} over every enabled mod, later mods winning. Files at a mod's top
    level (LEIA-ME.txt, receita.txt) are not game files."""
    # os.walk, not Path.rglob: MSYS2's Python 3.14 rglob yields mixed separators on Windows
    # ('mods\\x/data/...'), which Path.relative_to then rejects.
    files = {}
    for mod in enabled(mods):
        for root, dirs, names in os.walk(mod):
            dirs.sort()
            rel_root = os.path.relpath(root, mod)
            if rel_root == '.':
                continue  # top-level files (LEIA-ME.txt, receita.txt) are not game files
            for name in sorted(names):
                entry = os.path.join(rel_root, name).replace(os.sep, '/').replace('\\', '/')
                files[entry.lower()] = Path(root) / name
    return files


# Recipes: mods that cannot be shipped ready (they are made from the game's own files) hold a
# receita.txt naming the recipe; the file is built here from the player's copy, once.
RECIPES = {
    'placar-laliga-1314': ('data/ui/game/overlays/overlay_9002.big', 'placar_laliga'),
    # Ultimate Team legends: the card database with the main database's legends added.
    'lendas-ut': ('data/db/cards_ng_db.db', 'lendas_ut'),
}


def original_entry(run, entry):
    """An entry as the game ships it (the .orig archive when mods already replaced it)."""
    from fifa14_wc_stadiums import chunkzip_decode
    for big in sorted(run.glob('*.big')):
        src = run / (big.name + '.orig')
        src = src if src.exists() else big
        ents = {k.lower(): v for k, v in big_entries(src).items()}
        if entry in ents:
            off, size, _ = ents[entry]
            with open(src, 'rb') as f:
                f.seek(off)
                return chunkzip_decode(f.read(size))
    raise KeyError(entry)


def cook(run, mods):
    tools = Path(__file__).resolve().parent.parent / 'tools' / 'fifa14-mods'
    for mod in enabled(mods):
        recipe = mod / 'receita.txt'
        if not recipe.is_file():
            continue
        name = recipe.read_text(encoding='utf-8', errors='replace').strip().lower()
        if name not in RECIPES:
            print(f'Mods: {mod.name}: receita desconhecida "{name}"')
            continue
        entry, module = RECIPES[name]
        out = mod / entry
        if out.is_file():
            continue
        sys.path.insert(0, str(tools))
        recipe_module = __import__(module)
        import inspect
        if len(inspect.signature(recipe_module.build_bytes).parameters) > 1:
            # recipes that need other files of the game too (lendas-ut: the main database)
            built = recipe_module.build_bytes(original_entry(run, entry), lambda e: original_entry(run, e))
        else:
            built = recipe_module.build_bytes(original_entry(run, entry))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(built)
        print(f'Mods: {mod.name}: gerado a partir do jogo ({entry})')


def archives(run):
    """{entry path: archive name} for every BIG4 archive of the run folder (top level)."""
    where = {}
    for big in sorted(run.glob('*.big')):
        try:
            for name in big_entries(big):
                where.setdefault(name.lower(), big.name)
        except (ValueError, struct.error):
            continue
    return where


def keep_original(run, name):
    """<name>.orig (+ its .bh): hard links to the dump's files, made before the first rebuild."""
    for n in (name, name[:-4] + '.bh'):
        orig = run / (n + '.orig')
        if not orig.exists():
            os.link(run / n, orig)
    return run / (name + '.orig')


def rebuild(run, src, name, replace):
    """Copy src to run/name with the entries of `replace` ({entry: bytes}) appended."""
    entries = {k.lower(): v for k, v in big_entries(src).items()}
    tmp = run / (name + '.tmp')
    shutil.copyfile(src, tmp)
    moved = {}
    with open(tmp, 'r+b') as f:
        for entry, data in replace.items():
            off, size, pos = entries[entry]
            payload = chunkzip_encode(data)
            f.seek(0, 2)
            end = f.tell()
            f.write(bytes((-end) % 0x800))
            new_off = f.tell()
            f.write(payload)
            f.write(bytes((-f.tell()) % 0x800))
            f.seek(pos)
            f.write(struct.pack('>II', new_off, len(payload)))
            moved[(off, size)] = (new_off, len(payload))
        f.seek(0, 2)
        total = f.tell()
        f.seek(4)
        f.write(struct.pack('<I', total & 0xffffffff))
    bh_name = name[:-4] + '.bh'
    bh_src = run / (bh_name + '.orig')
    bh = bytearray(bh_src.read_bytes())
    for (off, size), new in moved.items():
        slots = [16 + 20 * i for i in range((len(bh) - 16) // 20)
                 if struct.unpack_from('>II', bh, 16 + 20 * i) == (off, size)]
        if len(slots) != 1:
            tmp.unlink()
            raise ValueError(f'{bh_name}: {len(slots)} index entries for a replaced file')
        struct.pack_into('>II', bh, slots[0], *new)
    bh_tmp = run / (bh_name + '.tmp')
    bh_tmp.write_bytes(bh)
    for final, t in ((run / name, tmp), (run / bh_name, bh_tmp)):
        if final.exists():
            final.unlink()  # never write through the hard link
        os.replace(t, final)


def restore(run, name):
    for n in (name, name[:-4] + '.bh'):
        orig = run / (n + '.orig')
        if orig.exists():
            (run / n).unlink(missing_ok=True)
            os.replace(orig, run / n)


PATCH = 'data_patch.big'  # empty in the game and read before the other archives


def write_patch(run, entries):
    """run/data_patch.big (+ .bh) = these entries; the game's empty one is kept as .orig."""
    import fifa14_bigpack
    keep_original(run, PATCH)
    fifa14_bigpack.write(run / PATCH, entries)


def main(run, mods, off=False):
    run, mods = Path(run), Path(mods)
    state_path = run / STATE
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    # Mods used to be applied by copying whole archives (up to 1.8 GB): undo any such copy.
    for name in list(state.get('applied', {})):
        restore(run, name)
        print(f'Mods: {name}: back to the original (mods now go to {PATCH})')
    state.pop('applied', None)
    if not off:
        cook(run, mods)
    files = {} if off else collect(mods)
    if not files:
        if state.get('patch'):
            restore(run, PATCH)
            print('Mods: no mods on; data_patch back to the original')
        state_path.write_text(json.dumps({}, indent=1))
        return 0
    # the entry names as the game spells them (a mod's own file names may differ in case)
    where = {k: v for k, v in archives(run).items() if v != PATCH}
    spelled = {}
    for name in (run / n for n in set(where.values())):
        try:
            for e in big_entries(name):
                spelled.setdefault(e.lower(), e)
        except (ValueError, struct.error):
            continue
    digest = hashlib.sha256()
    entries = []
    for entry in sorted(files):
        data = files[entry].read_bytes()
        digest.update(entry.encode() + b'\0' + hashlib.sha256(data).digest())
        if entry not in where:
            print(f'Mods: {entry}: new file (not in the game archives)')
        entries.append((spelled.get(entry, entry), data))
    stamp = digest.hexdigest()
    # rebuilt when the mods changed, or when the run folder got the game's empty one back
    current = run / PATCH
    if (state.get('patch') != stamp or not (run / (PATCH + '.orig')).exists()
            or not current.exists() or current.stat().st_size <= 64):
        write_patch(run, entries)
        print(f'Mods: {len(entries)} file(s) from {mods} -> {PATCH}')
    state_path.write_text(json.dumps({'patch': stamp}, indent=1))
    return 0


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if a != '--off']
    if len(args) != 2:
        sys.exit(__doc__)
    sys.exit(main(args[0], args[1], off='--off' in sys.argv[1:]))
