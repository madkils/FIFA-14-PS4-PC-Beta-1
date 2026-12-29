# SPDX-License-Identifier: GPL-2.0-or-later
"""fifa14 Ultimate Team starter packs ("icebreaker"), built from the player's own game database.

At the start of FUT the client downloads packs/icebreaker/icebreakerpacklist.json and shows one
captain + flag per pack (art icebreaker_captain<image> / icebreaker_flag<n> in cards0.big); the
chosen pack becomes the starter squad. EA served that file; here it is generated from
data/db/fifa_ng_db.db inside the game's data_startup.big, so no EA online data is shipped or served.
An empty answer made the client divide by zero (CardsDLL) right after the country/captain screen.

Format (read by CardsDLL; same shape as Impulsum14's PC file): packList[] of
  id, image, formation, manager, squad[23 playerids], teamId[23], rating[23], Rare[23],
  playStyle[23], Attribute1..6[23] (card stats), squadActives[6], kicktakers[6].
Slots follow formation f442: 11 starters, 7 substitutes, 5 reserves.

Cached in out/fifa14-data/icebreaker.json (delete it to rebuild).
"""
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'scripts'))
CACHE = os.path.join(HERE, '..', 'out', 'fifa14-data', 'icebreaker.json')
GAME_DIRS = [os.environ.get('BB_FIFA_GAME_DIR', ''), 'E:/games ps4/CUSA00111-port',
             'E:/games ps4/fifa 14 ps4/CUSA00111', 'E:/games ps4/CUSA00111']

PACKS = 5   # captain art 0..4 on the disc
# f442 slots: starters, bench, reserves (positions as the game's preferredposition codes)
GK, RB, CB, LB, RM, CM, LM, ST, LW, CAM = 0, 3, 5, 7, 12, 14, 16, 25, 27, 18
SLOTS = [GK, RB, CB, CB, LB, RM, CM, CM, LM, ST, ST,
         GK, CB, LB, CM, RM, ST, LW,
         CB, RB, CM, CAM, ST]
GROUPS = {GK: {0}, RB: {2, 3}, CB: {1, 4, 5, 6}, LB: {7, 8}, RM: {12, 23}, CM: {9, 10, 11, 13, 14, 15},
          LM: {16, 27}, ST: {20, 21, 22, 24, 25, 26}, LW: {16, 27}, CAM: {17, 18, 19}}
# Default club items equipped in a new squad (badge, home kit, away kit, ball, stadium): FUT item
# ids as the client expects them (same as Impulsum14's file).
SQUAD_ACTIVES = [6000070, 6000073, 6300070, 6400073, 8120092, 6200047]
INTERNATIONAL_LEAGUE = 78


def _avg(p, weights):
    return int(round(sum(p[k] * w for k, w in weights)))


def card_stats(p):
    """The six numbers on a FUT card (PAC SHO PAS DRI DEF PHY; for keepers DIV HAN KIC REF SPD POS)."""
    if p['preferredposition1'] == 0:
        return [p['gkdiving'], p['gkhandling'], p['gkkicking'], p['gkreflexes'],
                _avg(p, (('acceleration', .45), ('sprintspeed', .55))), p['gkpositioning']]
    return [_avg(p, (('acceleration', .45), ('sprintspeed', .55))),
            _avg(p, (('finishing', .45), ('longshots', .2), ('shotpower', .2), ('positioning', .05),
                     ('penalties', .05), ('volleys', .05))),
            _avg(p, (('shortpassing', .35), ('vision', .2), ('crossing', .2), ('longpassing', .15),
                     ('curve', .05), ('freekickaccuracy', .05))),
            _avg(p, (('dribbling', .5), ('ballcontrol', .35), ('agility', .1), ('balance', .05))),
            _avg(p, (('marking', .3), ('standingtackle', .3), ('slidingtackle', .2),
                     ('interceptions', .1), ('headingaccuracy', .1))),
            _avg(p, (('strength', .5), ('stamina', .25), ('aggression', .2), ('jumping', .05)))]


CARDS_BIG, CARDS_DB, CARDS_META = 'cards0.big', 'data/db/cards_ng_db.db', 'data/db/cards_ng_db-meta.xml'


def _game_db():
    """The Ultimate Team card database (cards0.big: cards_ng_db) when present: it holds the players,
    teams and leagues FUT can show. The main fifa_ng_db has 436 more players (the legends, rated up
    to 94) that FUT has no card for: they showed with no name or a placeholder name."""
    import fifa14_wc_stadiums as w
    for g in GAME_DIRS:
        big = os.path.join(g, CARDS_BIG) if g else ''
        if big and os.path.isfile(big):
            meta = w.big_read(big, CARDS_META).decode('latin1')
            # The legends mod (mods/lendas-ut) puts a card database with the legends added in
            # data_patch.big, which the game reads first: the server uses the same one.
            patch = os.path.join(g, 'data_patch.big')
            if os.path.isfile(patch):
                try:
                    return w, w.big_read(patch, CARDS_DB), meta
                except (KeyError, OSError, ValueError):
                    pass
            return w, w.big_read(big, CARDS_DB), meta
    for g in GAME_DIRS:
        big = os.path.join(g, w.MAIN_BIG) if g else ''
        if big and os.path.isfile(big):
            d = w.big_read(big, w.MAIN_DB)
            meta = w.big_read(big, w.MAIN_META).decode('latin1')
            return w, d, meta
    raise FileNotFoundError('fifa14 game folder with data_startup.big not found (set BB_FIFA_GAME_DIR)')


def build():
    w, d, meta = _game_db()
    players = {r['playerid']: r for r in w.db_table(d, meta, 'players').rows(d)}
    league = {r['teamid']: r['leagueid'] for r in w.db_table(d, meta, 'leagueteamlinks').rows(d)}
    club = {}
    for r in w.db_table(d, meta, 'teamplayerlinks').rows(d):
        if league.get(r['teamid']) not in (None, INTERNATIONAL_LEAGUE) and r['playerid'] in players:
            club.setdefault(r['playerid'], r['teamid'])
    pool = [p for pid, p in players.items() if pid in club]
    packs = []
    for i in range(PACKS):
        rnd = random.Random(1400 + i)
        used, slots = set(), []
        gold = set(rnd.sample(range(11), 3))          # three gold starters, the rest bronze/silver
        for s, pos in enumerate(SLOTS):
            lo, hi = (75, 79) if s in gold else ((65, 74) if s < 11 and rnd.random() < .3 else (55, 64))
            cand = [p for p in pool if p['playerid'] not in used and p['preferredposition1'] in GROUPS[pos]
                    and lo <= p['overallrating'] <= hi]
            if not cand:
                cand = [p for p in pool if p['playerid'] not in used and p['preferredposition1'] in GROUPS[pos]]
            p = rnd.choice(cand)
            used.add(p['playerid'])
            slots.append(p)
        pack = {'id': i, 'image': i, 'formation': 'f442', 'manager': 0,
                'squad': [p['playerid'] for p in slots], 'teamId': [club[p['playerid']] for p in slots],
                'rating': [p['overallrating'] for p in slots], 'Rare': [0] * len(slots),
                'playStyle': [250] * len(slots)}
        stats = [card_stats(p) for p in slots]
        for k in range(6):
            pack['Attribute%d' % (k + 1)] = [s[k] for s in stats]
        pack['squadActives'] = list(SQUAD_ACTIVES)
        pack['kicktakers'] = [0, 0, 0, 0, 0, slots[9]['playerid']]
        packs.append(pack)
    return {'packList': packs}


POSITION_NAMES = {0: 'GK', 1: 'CB', 2: 'RWB', 3: 'RB', 4: 'CB', 5: 'CB', 6: 'CB', 7: 'LB', 8: 'LWB',
                  9: 'CDM', 10: 'CDM', 11: 'CDM', 12: 'RM', 13: 'CM', 14: 'CM', 15: 'CM', 16: 'LM',
                  17: 'CAM', 18: 'CAM', 19: 'CAM', 20: 'CF', 21: 'CF', 22: 'CF', 23: 'RW', 24: 'ST',
                  25: 'ST', 26: 'ST', 27: 'LW'}
_PLAYERS = {}


def player_info(pid):
    """Card data of one player (rating, position, nation, club, six card stats) from the game DB,
    or None. The DB is read once per server run."""
    if not _PLAYERS:
        w, d, meta = _game_db()
        league = {r['teamid']: r['leagueid'] for r in w.db_table(d, meta, 'leagueteamlinks').rows(d)}
        club = {}
        for r in w.db_table(d, meta, 'teamplayerlinks').rows(d):
            if league.get(r['teamid']) not in (None, INTERNATIONAL_LEAGUE):
                club.setdefault(r['playerid'], (r['teamid'], league[r['teamid']]))
        for p in w.db_table(d, meta, 'players').rows(d):
            team, lg = club.get(p['playerid'], (0, 0))
            _PLAYERS[p['playerid']] = {
                'rating': p['overallrating'], 'position': POSITION_NAMES.get(p['preferredposition1'], 'CM'),
                'nation': p['nationality'], 'team': team, 'league': lg, 'stats': card_stats(p),
                # every card player has a club; a player with none came from the legends mod
                'legend': not team}
    return _PLAYERS.get(pid)


TIERS = {'bronze': (1, 64), 'silver': (65, 74), 'gold': (75, 99)}
# card table -> (itemType, cardsubtypeid)
STAFF_TABLES = {'managercards': ('manager', 4), 'headcoachcards': ('headCoach', 5), 'gkcoachcards': ('gkCoach', 6),
                'physiocards': ('physio', 7), 'fitnesscoachcards': ('fitnessCoach', 8)}
_STAFF = {}


CLUB_ITEM_TABLES = {'fcc_stadium': 'stadium', 'fcc_kitcards': 'kit', 'fcc_balls': 'ball', 'fcc_badgecards': 'badge'}
_CLUB_ITEMS = {}


def club_items():
    """Club items of the card DB (stadiums, kits, balls, badges) by resource id (carddbid)."""
    if not _CLUB_ITEMS:
        w, d, meta = _game_db()
        for table, kind in CLUB_ITEM_TABLES.items():
            try:
                rows = w.db_table(d, meta, table).rows(d)
            except (StopIteration, AttributeError, KeyError):
                continue
            for r in rows:
                _CLUB_ITEMS[r['carddbid']] = {
                    'resourceId': r['carddbid'], 'type': kind, 'assetId': r['assetid'], 'rating': r.get('value', 70),
                    'teamId': r.get('teamid', 0), 'category': r.get('category', 0),
                    'rare': 1 if r.get('rare', 0) or r.get('weightrare', 0) else 0,
                    'stadiumId': r.get('stadiumid', r['assetid']), 'year': r.get('year', 0),
                    'cardAssetId': r.get('cardassetid', 0)}
    return _CLUB_ITEMS


_BALL_ICONS = None


def has_card_picture(item) -> bool:
    """False for a ball whose card picture (ion_fut/artassets/cards_icon/cards_icon_<ball>.big) the
    game does not have: 36 of the 55 balls of the card DB showed an empty card. Other kinds: True."""
    global _BALL_ICONS
    if not item or item.get('type') != 'ball':
        return True
    if _BALL_ICONS is None:
        import re
        import fifa14_wc_stadiums as w
        found = set()
        for g in GAME_DIRS:
            if not g or not os.path.isdir(g):
                continue
            for name in os.listdir(g):
                if name.lower() in ('cards0.big', 'data_patch.big'):      # where the card pictures are
                    try:
                        for entry in w.big_entries(os.path.join(g, name)):
                            m = re.search(r'ion_fut/artassets/cards_icon/cards_icon_(\d+)\.big$', entry.lower())
                            if m:
                                found.add(int(m.group(1)))
                    except (OSError, ValueError, KeyError):
                        pass
            if found:
                break
        _BALL_ICONS = found
    return not _BALL_ICONS or item.get('assetId') in _BALL_ICONS   # no game files found: show all


def staff_cards():
    """Managers and staff of the card DB, by resource id (= the card's assetid)."""
    if not _STAFF:
        w, d, meta = _game_db()
        for table, (kind, sub) in STAFF_TABLES.items():
            try:
                rows = w.db_table(d, meta, table).rows(d)
            except (StopIteration, AttributeError, KeyError):
                continue
            for r in rows:
                _STAFF[r['assetid']] = {'id': r['assetid'], 'type': kind, 'sub': sub, 'rating': r.get('value', 60),
                                        'rare': r.get('rare', 0), 'attr': r.get('attribute', r.get('fieldpos', 0)),
                                        'amount': r.get('amount', 0), 'posbonus': r.get('posbonus', 0),
                                        'fieldpos': r.get('fieldpos', 0), 'nation': r.get('nation', 0)}
    return _STAFF


def legend_ids():
    """The legends (only with the lendas-ut mod on), best first."""
    player_info(0)
    return sorted((pid for pid, i in _PLAYERS.items() if i.get('legend')), key=lambda p: -_PLAYERS[p]['rating'])


def draw_players(rnd, tier, count, exclude=()):
    """Random club players of a card tier (bronze < 65, silver 65-74, gold 75+), from the game DB.
    Lower-rated golds are likelier (weight halves every 3 rating points above 75)."""
    player_info(0)  # loads the DB once
    lo, hi = TIERS[tier]
    pool = [pid for pid, i in _PLAYERS.items() if i['team'] and lo <= i['rating'] <= hi and pid not in exclude]
    out = []
    for _ in range(min(count, len(pool))):
        weights = [1.0 / (2 ** max(0, (_PLAYERS[pid]['rating'] - 75) / 3)) for pid in pool]
        pick = rnd.choices(pool, weights)[0]
        pool.remove(pick)
        out.append(pick)
    return out


def club_teams(rnd, count):
    """Random club team ids from the game DB (opponents for offline FUT tournaments)."""
    player_info(0)
    teams = sorted({i['team'] for i in _PLAYERS.values() if i['team']})
    return rnd.sample(teams, min(count, len(teams)))


def pack_list():
    try:
        with open(CACHE, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        pass
    data = build()
    try:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        with open(CACHE, 'w', encoding='utf-8') as f:
            json.dump(data, f)
    except OSError:
        pass
    return data


if __name__ == '__main__':
    out = build()
    for pk in out['packList']:
        print(pk['id'], pk['rating'][:11], pk['Attribute1'][:3])
