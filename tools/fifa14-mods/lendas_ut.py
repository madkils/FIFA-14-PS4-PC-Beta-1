"""FIFA 14 PS4 - Ultimate Team legends (recipe "lendas-ut" of the mods manager).

The Ultimate Team card database (cards0.big: data/db/cards_ng_db.db) has no row for the 436
legends the main database (data_startup.big: data/db/fifa_ng_db.db) holds: a legend card had
no name (or another player's). This builds the card database with those players added - their
player rows and their names - from the player's own copy of the game. Nothing of EA's is
shipped: the mods manager runs it on the player's PC and puts the result in data_patch.big.

The two databases share the players table layout (103 fields), so a player row moves as it is.
Names are strings (playernames.name): a table with strings keeps, after its 8-byte records, a
block = a Huffman tree (4-byte nodes: two u16 children, < 256 = node index, else a leaf with the
byte in the high half; bit 0 takes the first) and the strings (a length byte, then the codes
MSB first, each string starting on a byte); a record holds its string's byte offset in that
block in its low 32 bits. Then zero padding (the section, CRC included, is a multiple of 8
bytes) and the CRC of records..padding. The trees differ between the two databases, so the
names are decoded and the block is built again with a new tree.
"""
import heapq
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'scripts'))
import fifa14_wc_stadiums as w  # noqa: E402

MAIN_DB, MAIN_META = 'data/db/fifa_ng_db.db', 'data/db/fifa_ng_db-meta.xml'
CARDS_DB, CARDS_META = 'data/db/cards_ng_db.db', 'data/db/cards_ng_db-meta.xml'
NAME_FIELDS = ('firstnameid', 'lastnameid', 'commonnameid', 'playerjerseynameid')
NO_STRING = 0xFFFFFFFF


def raw_records(d, table):
    return [d[table.records + r * table.recbytes:table.records + (r + 1) * table.recbytes]
            for r in range(table.nvalid)]


def string_block(d, table):
    return d[table.end:table.end + struct.unpack_from('<I', d, table.offset + 12)[0]]


def decode_string(block, offset):
    if offset == NO_STRING:
        return None
    count, pos, out = block[offset], (offset + 1) * 8, bytearray()
    for _ in range(count):
        node = 0
        while True:
            bit = (block[pos >> 3] >> (7 - (pos & 7))) & 1
            pos += 1
            value = struct.unpack_from('<H', block, 4 * node + 2 * bit)[0]
            if value < 256:
                node = value
            else:
                out.append(value >> 8)
                break
    return bytes(out)


def table_strings(d, table):
    """{record index: bytes or None} of a one-string table (playernames)."""
    block = string_block(d, table)
    return [decode_string(block, struct.unpack_from('<I', rec, 0)[0]) for rec in raw_records(d, table)]


def build_block(strings):
    """(block, offsets): a Huffman tree for these strings and the strings encoded with it."""
    freq = {}
    for s in strings:
        for b in s or b'':
            freq[b] = freq.get(b, 0) + 1
    if not freq:
        freq[ord(' ')] = 1
    heap = [(n, i, ('leaf', b)) for i, (b, n) in enumerate(sorted(freq.items()))]
    heapq.heapify(heap)
    serial = len(heap)
    if len(heap) == 1:                        # one symbol: a root with it on both sides
        heap.append((0, serial, heap[0][2]))
    while len(heap) > 1:
        n1, _, a = heapq.heappop(heap)
        n2, _, b = heapq.heappop(heap)
        serial += 1
        heapq.heappush(heap, (n1 + n2, serial, ('node', a, b)))
    root = heap[0][2]
    nodes, codes = [], {}

    def place(tree):                          # breadth-first: the root is node 0
        order, queue = [], [tree]
        while queue:
            t = queue.pop(0)
            if t[0] == 'node':
                order.append(t)
                queue += [t[1], t[2]]
        index = {id(t): i for i, t in enumerate(order)}
        for t in order:
            nodes.append(tuple(c[1] << 8 if c[0] == 'leaf' else index[id(c)] for c in t[1:]))

        def walk(t, code):
            if t[0] == 'leaf':
                codes[t[1]] = code
            else:
                walk(t[1], code + '0')
                walk(t[2], code + '1')
        walk(tree, '')
    place(root)
    if len(nodes) >= 256:
        raise ValueError('too many symbols for the string tree')
    block = bytearray(b''.join(struct.pack('<HH', *n) for n in nodes))
    offsets = []
    for s in strings:
        if s is None:
            offsets.append(NO_STRING)
            continue
        if len(s) > 255:
            raise ValueError('string too long')
        offsets.append(len(block))
        bits = ''.join(codes[b] for b in s)
        bits += '0' * (-len(bits) % 8)
        block.append(len(s))
        block += int(bits, 2).to_bytes(len(bits) // 8, 'big') if bits else b''
    return bytes(block), offsets


def with_string_table(d, table, records, block):
    """The database with a one-string table's records and string block replaced."""
    n, base, entries = w.db_directory(d)
    rel = table.offset - base
    nxt = min((base + o for _, o in entries if base + o > table.offset), default=len(d))
    head = bytearray(d[table.offset:table.records])
    struct.pack_into('<I', head, 12, len(block))
    struct.pack_into('<HH', head, 0x10, len(records), len(records))
    struct.pack_into('<I', head, 0x20, w.crc(bytes(head[:0x20])))
    body = b''.join(records) + block
    body += bytes(-(len(head) + len(body) + 4) % 8)
    section = bytes(head) + body
    section += struct.pack('<I', w.crc(section[0x24:]))
    out = bytearray(d[:table.offset]) + section + d[nxt:]
    delta = len(section) - (nxt - table.offset)
    for i, (s, o) in enumerate(entries):
        if o > rel:
            struct.pack_into('<I', out, 0x1c + 8 * i, o + delta)
    struct.pack_into('<I', out, 0x18 + 8 * n, w.crc(bytes(out[0x18:0x18 + 8 * n])))
    struct.pack_into('<I', out, 0x8, len(out))
    struct.pack_into('<I', out, 0x14, w.crc(bytes(out[:0x14])))
    return bytes(out)


def build_db(main_db, main_meta, cards_db, cards_meta, log=print):
    cards_ids = {r['playerid'] for r in w.db_table(cards_db, cards_meta, 'players').rows(cards_db)}
    legends = [r for r in w.db_table(main_db, main_meta, 'players').rows(main_db)
               if r['playerid'] not in cards_ids]
    if not legends:
        log('Lendas: o banco de cartas ja tem todos os jogadores')
        return cards_db
    main_table = w.db_table(main_db, main_meta, 'playernames')
    main_text = {row['nameid']: text for row, text in
                 zip(main_table.rows(main_db), table_strings(main_db, main_table))}
    names_table = w.db_table(cards_db, cards_meta, 'playernames')
    card_rows = names_table.rows(cards_db)
    card_raw = raw_records(cards_db, names_table)
    texts = table_strings(cards_db, names_table)
    by_text = {t: r['nameid'] for r, t in zip(card_rows, texts) if t is not None}
    next_id = max(r['nameid'] for r in card_rows) + 1
    remap, new_raw = {}, []
    for row in legends:
        for field in NAME_FIELDS:
            old = row.get(field, 0)
            if not old or old in remap:
                continue
            text = main_text.get(old)
            if text is None:
                remap[old] = 0
            elif text in by_text:
                remap[old] = by_text[text]
            else:
                if next_id > 28999:                         # the field's rangehigh
                    raise ValueError('no free name ids left')
                remap[old] = by_text[text] = next_id
                rec = bytearray(card_raw[1])
                val = int.from_bytes(rec, 'little')
                val = (val & ~(0x7FFF << 48)) | (next_id << 48)     # nameid: bits 48..62
                new_raw.append(val.to_bytes(len(rec), 'little'))
                texts.append(text)
                next_id += 1
    block, offsets = build_block(texts)
    records = []
    for rec, off in zip(card_raw + new_raw, offsets):
        val = int.from_bytes(rec, 'little')
        records.append(((val & ~0xFFFFFFFF) | off).to_bytes(len(rec), 'little'))
    out = with_string_table(cards_db, names_table, records, block)
    players = w.db_table(out, cards_meta, 'players')
    added = []
    for row in legends:
        row = dict(row)
        for field in NAME_FIELDS:
            if row.get(field):
                row[field] = remap.get(row[field], 0)
        added.append(players.encode(row))
    out = w.db_with_records(out, players, raw_records(out, players) + added)
    log(f'Lendas: {len(legends)} jogadores e {len(new_raw)} nomes acrescentados ao banco de cartas')
    return out


def build_bytes(original, entry_of):
    """The mods manager's hook: `original` is cards_ng_db.db as the game ships it, `entry_of`
    reads any other file of the player's game."""
    return build_db(entry_of(MAIN_DB), entry_of(MAIN_META).decode('latin1'),
                    original, entry_of(CARDS_META).decode('latin1'))


if __name__ == '__main__':
    game = sys.argv[1] if len(sys.argv) > 1 else 'E:/games ps4/CUSA00111-port'
    main = w.big_read(os.path.join(game, 'data_startup.big'), MAIN_DB)
    main_meta = w.big_read(os.path.join(game, 'data_startup.big'), MAIN_META).decode('latin1')
    cards = w.big_read(os.path.join(game, 'cards0.big'), CARDS_DB)
    cards_meta = w.big_read(os.path.join(game, 'cards0.big'), CARDS_META).decode('latin1')
    built = build_db(main, main_meta, cards, cards_meta)
    if len(sys.argv) > 2:
        with open(sys.argv[2], 'wb') as f:
            f.write(built)
