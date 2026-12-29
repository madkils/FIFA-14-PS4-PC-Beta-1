"""fifa14 mod: La Liga 2013/14 TV scoreboard look for the in-match scoreboard (overlay_9002).

    python placar_laliga.py <original overlay_9002.big> <output overlay_9002.big>

The original is extracted from data_front_end.big (bigget.py). Changes, all inside the overlay:
- Apt code: the clock goes where the EA SPORTS logo was (FOUR/FIVE_DIGIT_X), and the team
  colour tint is kept only on the thin bars (the code finds homeTeamBox, awayTeamBox, tint and
  eaLogo by name through the constant table; renamed constants are not found, so not tinted).
- Edit texts of the clock digits: dark navy instead of light grey.
- Images: the EA SPORTS logo becomes the white clock box, the board background blue, the team
  name boxes transparent (the names sit on the blue panel).
Reference: referencia-placar-laliga-1314.png.
"""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxt5  # noqa: E402

CLOCK_X = (-158, -150)           # FOUR_DIGIT_X, FIVE_DIGIT_X (original 214, 222)
DIGIT_COLOUR = bytes.fromhex('40231bff')   # stored B, G, R, A: navy 1b2340
# bgMid (the stretched body: shape -7.5..7.5, placed at x 16 with x scale 32.2 = -225..257) ends
# where the clock was; it now ends just after the away team bar (151).
BG_MID = (-32.0, 25.7)  # x, x scale
CLOCK_BOX_YSCALE = 1.3
# The code tints pieces with the team colours: new Color(parent.child).setTransform(...). These
# lookups get a child name that does not exist, so only the thin team bars keep their colour.
UNTINTED = (('clockBG', 'bgLeft'), ('clockBG', 'bgMid'), ('clockBG', 'bgRight'),
            ('clockContent', 'homeTeamBox'), ('clockContent', 'awayTeamBox'),
            ('clockContent', 'gameTime'), ('clockContent', 'eaLogo'),
            ('clockContent', 'homeTeamName', 'txt'), ('clockContent', 'awayTeamName', 'txt'),
            ('clockContent', 'homeTeamScore', 'txt'), ('clockContent', 'awayTeamScore', 'txt'),
            ('clockContent', 'dash', 'txt'))
PUSH_CONSTANT = (0xa1, 0xa2, 0xae, 0xaf)
DIGIT_CHARS = range(0x3a, 0x40)  # txtSec, txtTenSec, txtMin, txtTenMin, txtColon, txtHundredMin
WHITE_CHARS = (0x32, 0x34, 0x36, 0x38)  # team names, scores, dash (white on the blue panel)
BLUE_TOP, BLUE_BOTTOM = (40, 104, 182), (16, 58, 124)
BG_IMAGES = ('29', '32')  # bgLeft, bgMid: white top half = the board body (was team-tinted)


def entries(d):
    n = struct.unpack('>I', d[8:12])[0]
    p, out = 16, {}
    for _ in range(n):
        off, size = struct.unpack('>II', d[p:p + 8])
        e = d.index(b'\0', p + 8)
        out[d[p + 8:e].decode()] = (off, size)
        p = e + 1
    return out


def const_index(con, name):
    cnt = struct.unpack_from('<Q', con, 0x20)[0]
    ptr = struct.unpack_from('<Q', con, 0x28)[0]
    for i in range(cnt):
        t, v = struct.unpack_from('<QQ', con, ptr + 16 * i)
        if t == 1 and con[v:con.find(b'\0', v)] == name.encode():
            return i
    raise KeyError(name)


class Img:
    """RGBA pixels (no PIL: the release package's Python has only the standard library)."""

    def __init__(self, w, h, px=None):
        self.w, self.h = w, h
        self.px = bytearray(px) if px is not None else bytearray(w * h * 4)

    def get(self, x, y):
        o = (y * self.w + x) * 4
        return tuple(self.px[o:o + 4])

    def put(self, x, y, c):
        o = (y * self.w + x) * 4
        self.px[o:o + 4] = bytes(c)

    def fill_rows(self, y0, rows, top, bottom):
        """Rows y0.. get a vertical gradient (opaque)."""
        for i in range(rows):
            t = i / max(1, rows - 1)
            c = tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,)
            for x in range(self.w):
                self.put(x, y0 + i, c)


def image(d, ent, name):
    off, size = ent[name]
    h, w = struct.unpack_from('<II', d, off + 12)
    return Img(w, h, dxt5.decode(bytes(d[off + 128:off + size]), w, h))


def put_image(d, ent, name, im):
    off, size = ent[name]
    h, w = struct.unpack_from('<II', d, off + 12)
    assert (im.w, im.h) == (w, h)
    blocks = dxt5.encode(im.px, w, h)
    assert 128 + len(blocks) == size, (name, size, len(blocks))
    d[off + 128:off + size] = blocks  # the original header stays


WHITE_TOP, WHITE_BOTTOM = (250, 250, 250), (214, 218, 224)


def build(src, dst):
    Path(dst).write_bytes(build_bytes(Path(src).read_bytes()))


def build_bytes(original):
    """The original overlay_9002.big (bytes) -> the La Liga one."""
    d = bytearray(original)
    ent = entries(d)
    aoff, asize = ent['0']
    coff, csize = ent['1']
    apt = d[aoff:aoff + asize]
    con = d[coff:coff + csize]

    # clock position constants: EA push constant (a2 idx) + push short (b6 i16)
    for idx, val in zip((0x45, 0x44), CLOCK_X):
        at = apt.find(bytes([0xa2, idx, 0xb6]))
        assert at > 0 and apt.find(bytes([0xa2, idx, 0xb6]), at + 1) < 0
        struct.pack_into('<h', apt, at + 3, val)
    # The code swaps a white team colour for the secondary one (homeTeamColor == COLOR_WHITE);
    # on the La Liga board a white team (Real Madrid) has a white bar. COLOR_WHITE (only used by
    # those two comparisons) gets a value no team colour has: push long 0x00ffffff -> 0x01010101.
    at = apt.find(bytes([0xa2, const_index(con, 'COLOR_WHITE'), 0xb7, 0xff, 0xff, 0xff, 0x00]))
    assert at > 0
    apt[at + 3:at + 7] = b'\x01\x01\x01\x01'
    # The clock box (eaLogo's image) is lower than the board: stretch it to the full height.
    name_at = apt.find(b'\0eaLogo\0') + 1
    rec = [j - 0x38 for j in range(0, len(apt) - 8, 4) if struct.unpack_from('<Q', apt, j)[0] == name_at]
    assert len(rec) == 1
    struct.pack_into('<f', apt, rec[0] + 32, CLOCK_BOX_YSCALE)
    # bgMid placement (PlaceObject: name pointer at +0x38, matrix a at +20, x at +36)
    name_at = apt.find(b'\0bgMid\0') + 1
    rec = [j - 0x38 for j in range(0, len(apt) - 8, 4) if struct.unpack_from('<Q', apt, j)[0] == name_at]
    assert len(rec) == 1
    struct.pack_into('<f', apt, rec[0] + 20, BG_MID[1])
    struct.pack_into('<f', apt, rec[0] + 36, BG_MID[0])
    # digit colour: characters table of the movie (pointer at 0x328 + 0x40)
    chars = struct.unpack_from('<Q', apt, 0x328 + 0x40)[0]
    for group, colour in ((DIGIT_CHARS, DIGIT_COLOUR), (WHITE_CHARS, b'\xff\xff\xff\xff')):
        for c in group:
            p = struct.unpack_from('<Q', apt, chars + 8 * c)[0]
            assert struct.unpack_from('<I', apt, p)[0] == 2  # edit text
            apt[p + 0x38:p + 0x3c] = colour
    # untinted pieces
    cnt = struct.unpack_from('<Q', con, 0x20)[0]
    ptr = struct.unpack_from('<Q', con, 0x28)[0]
    const = {}
    for i in range(cnt):
        t, v = struct.unpack_from('<QQ', con, ptr + 16 * i)
        if t == 1:
            const.setdefault(con[v:con.find(b'\0', v)].decode('latin1'), i)
    for path in UNTINTED:
        n = 2 * len(path)

        def match(j):
            return (all(apt[j + 2 * k] in PUSH_CONSTANT and apt[j + 2 * k + 1] == const[name]
                        for k, name in enumerate(path))
                    and apt[j + n] == 0x5a and apt[j + n + 1] in PUSH_CONSTANT
                    and apt[j + n + 2] == const['Color'])
        hits = [j for j in range(len(apt) - n - 3) if match(j)]
        assert len(hits) == 1, (path, hits)
        apt[hits[0] + n - 1] = const['cafe']  # last member of the path: one that does not exist
    d[aoff:aoff + asize] = apt
    d[coff:coff + csize] = con

    # images
    old = image(d, ent, '36')
    box = Img(old.w, old.h)
    box.fill_rows(1, old.h - 2, WHITE_TOP, WHITE_BOTTOM)
    put_image(d, ent, '36', box)
    for name in BG_IMAGES:
        bg = image(d, ent, name)
        rows = bg.h // 2
        for y in range(rows):
            t = y / max(1, rows - 1)
            blue = [int(a + (b - a) * t) for a, b in zip(BLUE_TOP, BLUE_BOTTOM)]
            for x in range(bg.w):
                r, g, b, a = bg.get(x, y)
                k = (r + g + b) / 765  # keep the original shading
                bg.put(x, y, (int(blue[0] * k), int(blue[1] * k), int(blue[2] * k), a))
        put_image(d, ent, name, bg)
    # Left end (image 26, was team-tinted): an arrow on the EA board; the TV board has a straight
    # end, so its top half becomes a full white box like the clock's.
    left = image(d, ent, '26')
    left.fill_rows(1, left.h // 2 - 2, WHITE_TOP, WHITE_BOTTOM)
    put_image(d, ent, '26', left)
    old = image(d, ent, '39')
    put_image(d, ent, '39', Img(old.w, old.h))  # transparent
    return bytes(d)


if __name__ == '__main__':
    build(sys.argv[1], sys.argv[2])
    print('ok')
