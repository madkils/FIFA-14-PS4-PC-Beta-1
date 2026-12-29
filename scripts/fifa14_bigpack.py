#!/usr/bin/env python3
"""fifa14: write a whole BIG4 archive and its .bh index from scratch.

    python fifa14_bigpack.py <out.big> <folder>     every file under <folder>, named by its path

The game ships data_patch.big / data_patch_extra.big empty (64 bytes, no entries): the slot EA
kept for title updates. The mod manager fills them with the mods' files, so a mod never needs a
copy of the multi-gigabyte archives.

BIG4 (big-endian except the size): "BIG4", u32 LE file size, u32 entry count, u32 end of the
directory; the directory is {u32 offset, u32 size, name\\0} per entry; data aligned to 64 bytes.
.bh ("ViV4"): u32 LE file size, u32 count, u32 file size; then per entry, in the BIG's order,
{u32 offset, u32 size, u32 0, u64 hash}, hash = DJB2 over 64 bits of the entry name
(h = h * 33 + byte, from 5381), verified against every entry of the game's own indexes.
Entries are stored chunkzip-compressed like the game's own (already-chunkzip data is kept).
"""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fifa14_wc_stadiums import chunkzip_encode  # noqa: E402

ALIGN = 64


def djb2_64(name: bytes) -> int:
    h = 5381
    for c in name:
        h = (h * 33 + c) & 0xffffffffffffffff
    return h


def pack(entries):
    """entries: list of (name str, data bytes) -> (big bytes, bh bytes)."""
    names = [n.replace('\\', '/').encode('latin-1') for n, _ in entries]
    if len(set(names)) != len(names):
        raise ValueError('duplicate entry names')
    payloads = [d if d[:8] == b'chunkzip' else chunkzip_encode(d) for _, d in entries]
    dir_end = 16 + sum(8 + len(n) + 1 for n in names)
    offsets, at = [], -(-dir_end // ALIGN) * ALIGN
    for p in payloads:
        offsets.append(at)
        at = -(-(at + len(p)) // ALIGN) * ALIGN
    total = at if payloads else dir_end
    big = bytearray(total)
    big[0:16] = b'BIG4' + struct.pack('<I', total) + struct.pack('>II', len(names), dir_end)
    q = 16
    for n, off, p in zip(names, offsets, payloads):
        big[q:q + 8] = struct.pack('>II', off, len(p))
        q += 8
        big[q:q + len(n) + 1] = n + b'\0'
        q += len(n) + 1
        big[off:off + len(p)] = p
    bh_size = 16 + 20 * len(names)
    bh = bytearray(b'ViV4' + struct.pack('<I', bh_size) + struct.pack('>II', len(names), bh_size))
    for n, off, p in zip(names, offsets, payloads):
        bh += struct.pack('>IIIQ', off, len(p), 0, djb2_64(n))
    return bytes(big), bytes(bh)


def write(big_path, entries):
    big, bh = pack(entries)
    big_path = Path(big_path)
    for path, data in ((big_path, big), (big_path.with_suffix('.bh'), bh)):
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_bytes(data)
        if path.exists():
            path.unlink()  # may be a hard link to the dump: never write through it
        tmp.rename(path)


def main(argv):
    out, folder = Path(argv[0]), Path(argv[1])
    files = sorted(p for p in folder.rglob('*') if p.is_file())
    write(out, [(p.relative_to(folder).as_posix(), p.read_bytes()) for p in files])
    print(f'{out}: {len(files)} entries')


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
