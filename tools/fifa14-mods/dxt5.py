"""Minimal DXT5 (BC3) encoder/decoder in pure Python for the small UI images of FIFA 14 mods.

encode(rgba_bytes, width, height) -> DXT5 blocks; dds(width, height, blocks) -> DDS file bytes
(no mipmaps, like the scoreboard images). Quality: endpoint pair = darkest/brightest pixel of the
block, which is fine for flat colours and gradients.
"""
import struct


def _565(r, g, b):
    return ((r * 31 + 127) // 255) << 11 | ((g * 63 + 127) // 255) << 5 | ((b * 31 + 127) // 255)


def _un565(c):
    r, g, b = c >> 11 & 31, c >> 5 & 63, c & 31
    return (r * 255 + 15) // 31, (g * 255 + 31) // 63, (b * 255 + 15) // 31


def _block(px):
    """px: 16 (r, g, b, a) tuples -> 16 bytes."""
    alphas = [p[3] for p in px]
    a0, a1 = max(alphas), min(alphas)
    if a0 == a1:
        abits = 0
        a1 = a0 - 1 if a0 > 0 else 0
        if a0 == 0:
            a0, a1 = 1, 0
            abits = sum(1 << (3 * i) for i in range(16))  # index 1 = a1 = 0
    else:
        pal = [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
        abits = 0
        for i, a in enumerate(alphas):
            k = min(range(8), key=lambda j: abs(pal[j] - a))
            abits |= k << (3 * i)
    lum = [p[0] * 3 + p[1] * 6 + p[2] for p in px]
    hi, lo = px[lum.index(max(lum))], px[lum.index(min(lum))]
    c0, c1 = _565(*hi[:3]), _565(*lo[:3])
    if c0 < c1:
        c0, c1 = c1, c0
    if c0 == c1:
        cbits = 0
    else:
        e0, e1 = _un565(c0), _un565(c1)
        pal = [e0, e1, tuple((2 * x + y) // 3 for x, y in zip(e0, e1)),
               tuple((x + 2 * y) // 3 for x, y in zip(e0, e1))]
        cbits = 0
        for i, p in enumerate(px):
            k = min(range(4), key=lambda j: sum((pal[j][c] - p[c]) ** 2 for c in range(3)))
            cbits |= k << (2 * i)
    return bytes([a0, a1]) + abits.to_bytes(6, 'little') + struct.pack('<HHI', c0, c1, cbits)


def encode(rgba, width, height):
    out = bytearray()
    for by in range(0, height, 4):
        for bx in range(0, width, 4):
            px = []
            for y in range(4):
                for x in range(4):
                    o = ((by + y) * width + bx + x) * 4
                    px.append(tuple(rgba[o:o + 4]))
            out += _block(px)
    return bytes(out)


def decode(blocks, width, height):
    """DXT5 blocks -> RGBA bytes (row-major)."""
    out = bytearray(width * height * 4)
    i = 0
    for by in range(0, height, 4):
        for bx in range(0, width, 4):
            b = blocks[i:i + 16]
            i += 16
            a0, a1 = b[0], b[1]
            if a0 > a1:
                ap = [a0, a1] + [((7 - k) * a0 + k * a1) // 7 for k in range(1, 7)]
            else:
                ap = [a0, a1] + [((5 - k) * a0 + k * a1) // 5 for k in range(1, 5)] + [0, 255]
            abits = int.from_bytes(b[2:8], 'little')
            c0, c1, cbits = struct.unpack_from('<HHI', b, 8)
            e0, e1 = _un565(c0), _un565(c1)
            cp = [e0, e1, tuple((2 * x + y) // 3 for x, y in zip(e0, e1)),
                  tuple((x + 2 * y) // 3 for x, y in zip(e0, e1))]
            for k in range(16):
                x, y = bx + k % 4, by + k // 4
                if x < width and y < height:
                    o = (y * width + x) * 4
                    out[o:o + 3] = bytes(cp[cbits >> (2 * k) & 3])
                    out[o + 3] = ap[abits >> (3 * k) & 7]
    return out


def dds(width, height, blocks):
    head = bytearray(128)
    head[0:4] = b'DDS '
    struct.pack_into('<7I', head, 4, 124, 0x81007, height, width, len(blocks), 0, 0)
    struct.pack_into('<2I4s', head, 76, 32, 4, b'DXT5')
    struct.pack_into('<I', head, 108, 0x1000)
    return bytes(head) + blocks
