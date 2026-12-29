# SPDX-License-Identifier: GPL-2.0-or-later
"""fifa14 Ultimate Team (FUT) HTTP backend for the private server (tools/ufc3_server.py).

FIFA 14's Ultimate Team talks to EA's FUT web service over HTTP (the game's 80/443 arrive here as
40080/40443). EA's service is gone, so this answers it locally. Routes match by path suffix, as the
FIFA 14 server emulator Impulsum14 (Mk0M) does; the client's base path varies (/game/fifa14/...,
/ut/game/fifa14/..., /fut/rs4/ut/game/fifa14/...), so only the suffix is matched.

One local FUT profile per machine, kept in out/fifa14-data/fut_profile.json, so a club built in one
run is still there the next. Coins live in the profile: the launcher option "Moedas infinitas" pins them.

This is not a full FUT server; it is enough for the client to open Ultimate Team, create a club and
load the squad. Unknown FUT paths get a logged, empty 200 (never a 404, which stalls the client).
Shapes follow Impulsum14's WebServer.cs and the futapi project; fields proven wrong in game move here.
"""
import json
import os
import re
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE_PATH = os.environ.get('BB_FUT_PROFILE') or os.path.join(
    HERE, '..', 'out', 'fifa14-data', 'fut_profile.json')

PERSONA_ID = 1000000001                  # the first local account (fallback when nobody is known)
# A request from another PC that names no player (no FUT session, an address never signed in):
# a throwaway club, never somebody else's (Beta 2: it fell back to PERSONA_ID, the host's club).
GUEST_ID = 999999999
DEFAULT_COINS = 10_000_000               # starting balance of a new club: everything can be bought
RARE_FROM = 75                           # gold cards (75+) are shown as rare cards
# Infinite coins (launcher, tab ONLINE: moedas_infinitas=1 in the host's fifa14-launcher.ini, read
# again whenever the file changes, so it switches without restarting the server; BB_FUT_INFINITE_COINS
# 1/0 overrides): every club on this server has INFINITE_COINS and nothing bought is charged.
INFINITE_COINS = DEFAULT_COINS
LAUNCHER_INI = os.path.join(HERE, '..', 'fifa14-launcher.ini')
_INI_CACHE = {'mtime': None, 'on': False}


def _infinite_coins() -> bool:
    env = os.environ.get('BB_FUT_INFINITE_COINS', '')
    if env in ('0', '1'):
        return env == '1'
    try:
        mtime = os.path.getmtime(LAUNCHER_INI)
    except OSError:
        return False
    if mtime != _INI_CACHE['mtime']:
        on = False
        try:
            with open(LAUNCHER_INI, encoding='utf-8-sig') as f:
                for line in f:
                    key, eq, value = line.partition('=')
                    if eq and key.strip() == 'moedas_infinitas':
                        on = value.strip() == '1'
        except OSError:
            pass
        _INI_CACHE.update(mtime=mtime, on=on)
    return _INI_CACHE['on']


def _charge(p: dict, amount: int) -> None:
    if not _infinite_coins():
        p['coins'] = max(0, p['coins'] - amount)


def _env_int(name, default):
    try:
        return int(os.environ.get(name, '') or default)
    except ValueError:
        return default


# Card kinds: the card's look comes from rareflag (0 common, 1 rare, 3 in-form = black card,
# 12 legend = white card; BB_FUT_IF_RAREFLAG / BB_FUT_LEGEND_RAREFLAG to try others;
# BB_FUT_TEST_CARDS=1 puts 16 gold players with rareflag 0..15 - shown as their rating - in the
# unassigned items to see each one).
IF_BASE = 50331648                       # an in-form card's item id: the player's id + IF_BASE
IF_RAREFLAG = _env_int('BB_FUT_IF_RAREFLAG', 3)
LEGEND_RAREFLAG = _env_int('BB_FUT_LEGEND_RAREFLAG', 12)
IF_BOOST = 3                             # rating and stats of an in-form card
RARE_SHARE = 35                          # % of the bronze/silver/gold players that are rare


def _tier(rating):
    return 0 if rating < 65 else 1 if rating < 75 else 2


def _is_rare(pid, rating):
    """Rare cards: every gold 75+ as before, and a fixed share of the others (by player id)."""
    return rating >= RARE_FROM or (pid * 2654435761) % 100 < RARE_SHARE


def _card(item_id):
    """(player id, kind) of a player item id: kind 'if' (in-form), 'legend', 'rare' or 'common'."""
    if item_id >= IF_BASE and item_id % IF_BASE:
        return item_id % IF_BASE, 'if'
    info = _packs().player_info(item_id) or {}
    if info.get('legend'):
        return item_id, 'legend'
    return item_id, 'rare' if _is_rare(item_id, info.get('rating', 60)) else 'common'
# SKUs the client may check its own against in skuAccessList (ownership of FUT for the platform).
SKU_ACCESS = {'FFA14PS4': 1, 'FFA14PS3': 1, 'FFA14XBX': 1, 'FFA14XONE': 1, 'FFA14PCC': 1, 'FFA14CAP': 1}


# ---- whose club: one FUT profile per account ----
# Every player on the server has a club of their own (fut_profile_<persona id>.json next to
# PROFILE_PATH). The FUT login (POST .../auth) names the persona (nucleusPersonaId); it gets a
# session id of its own (X-UT-SID) and its address is remembered, so the later requests are
# matched by session header, else by address. The maps live in fut_sessions.json, so they
# survive a reload of this module. The old single fut_profile.json goes to the first account
# that opens FUT (nobody loses the club they had).
_CURRENT = {'pid': PERSONA_ID, 'name': 'Player', 'peer': ''}


def current() -> int:
    return _CURRENT['pid']


def current_name() -> str:
    return _CURRENT['name']


def sid_for(pid: int) -> str:
    return 'fifa14-fut-%d' % pid


SID = sid_for(PERSONA_ID)  # kept for older callers


def _data_dir() -> str:
    return os.path.dirname(os.path.abspath(PROFILE_PATH))


def _sessions_path() -> str:
    return os.path.join(_data_dir(), 'fut_sessions.json')


def _sessions() -> dict:
    try:
        with open(_sessions_path(), encoding='utf-8') as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault('ip', {})
    d.setdefault('names', {})
    return d


def _write_json(path: str, data) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        pass


def _remember(pid: int, name: str, peer: str) -> None:
    d = _sessions()
    if peer:
        d['ip'][peer] = pid
    if name:
        d['names'][str(pid)] = name
    _write_json(_sessions_path(), d)


def _is_local(peer: str) -> bool:
    """The game on the PC that runs the server (or the server's own test copies)."""
    return not peer or peer.startswith('127.')


def _who(headers, peer: str):
    """(persona id, name) of the player making this request."""
    d = _sessions()
    h = {k.lower(): v for k, v in (headers or {}).items()}
    pid = None
    for key in ('x-ut-sid', 'x-pow-sid', 'sid'):
        v = h.get(key) or ''
        if v.startswith('fifa14-fut-') and v[11:].isdigit():
            pid = int(v[11:])
            break
    if pid is None:
        v = h.get('easw-session-data-nucleus-id') or ''
        if v.isdigit():
            pid = int(v)
    if pid is None and peer in d['ip']:
        pid = int(d['ip'][peer])
    if pid is None:
        pid = PERSONA_ID if _is_local(peer) else GUEST_ID
    return pid, d['names'].get(str(pid), 'Player')


def _profile_path(pid: int) -> str:
    path = os.path.join(_data_dir(), 'fut_profile_%d.json' % pid)
    owner = os.path.join(_data_dir(), 'fut_profile.owner')
    # Only the host's own game inherits it: a friend across the internet opening the UT first
    # must not get the host's club.
    if (not os.path.exists(path) and os.path.exists(PROFILE_PATH) and not os.path.exists(owner)
            and _is_local(_CURRENT.get('peer', ''))):
        try:  # the club made before clubs per account: it becomes this (first) player's
            with open(PROFILE_PATH, encoding='utf-8') as f:
                old = f.read()
            with open(path, 'w', encoding='utf-8') as f:
                f.write(old)
            with open(owner, 'w', encoding='utf-8') as f:
                f.write(str(pid))
            print('fut: the existing club is now persona %d\'s' % pid, flush=True)
        except OSError:
            pass
    return path


def _load() -> dict:
    try:
        with open(_profile_path(current()), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(p: dict) -> None:
    _write_json(_profile_path(current()), p)


def profile() -> dict:
    p = _load()
    p.setdefault('established', False)        # False => new player, no club yet (STATE_WELCOME)
    p.setdefault('clubName', '')
    p.setdefault('clubAbbr', '')
    p.setdefault('teamId', 1)
    p.setdefault('badgeId', 0)
    p.setdefault('coins', DEFAULT_COINS)
    if _infinite_coins():
        p['coins'] = max(p['coins'], INFINITE_COINS)
    p.setdefault('divisionOnline', 10)
    p.setdefault('divisionOffline', 10)
    p.setdefault('won', 0)
    p.setdefault('draw', 0)
    p.setdefault('loss', 0)
    p.setdefault('establishedAt', 0)
    p.setdefault('personaName', 'Player')
    # Items the game's databases do not know (a card with no database row made the club hub
    # crash) leave the club and the unassigned items: impossible ids for good, the others (a
    # legend while the legends mod is off) kept aside until they are known again.
    hidden = [h for h in p.get('hiddenItems', []) if isinstance(h, list) and len(h) == 2]
    back = [h for h in hidden if _known_item(h[1])]
    for key, item in back:
        if item not in p.setdefault(key, []):
            p[key].append(item)
    hidden = [h for h in hidden if h not in back]
    for key in ('inventory', 'pending'):
        if not isinstance(p.get(key), list):
            continue
        keep = []
        for i in p[key]:
            if _known_item(i):
                keep.append(i)
            elif isinstance(i, int) and 0 < i < 2 ** 31 and [key, i] not in hidden:
                hidden.append([key, i])
        p[key] = keep
    p['hiddenItems'] = hidden
    return p


def _known_item(item_id) -> bool:
    try:
        item_id = int(item_id)
    except (TypeError, ValueError):
        return False
    packs = _packs()
    if item_id in packs.staff_cards() or item_id in packs.club_items():
        return True
    pid, _ = _card(item_id)
    return packs.player_info(pid) is not None


ROSTER_UPDATE_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n<squad>\n  <squadInfoSet>\n    <squadInfo platform="ps4">\n'
    '      <dbMajor>0</dbMajor>\n      <dbMinor>0</dbMinor>\n      <dbMajorCRC>0</dbMajorCRC>\n'
    '      <dbMinorCRC>0</dbMinorCRC>\n      <dbMajorLoc></dbMajorLoc>\n      <dbMinorLoc></dbMinorLoc>\n'
    '      <dbSchemaCRC></dbSchemaCRC>\n      <dbFUTVer>0</dbFUTVer>\n      <dbFUTCRC>0</dbFUTCRC>\n'
    '      <dbFUTLoc></dbFUTLoc>\n      <imagepathbase></imagepathbase>\n      <assetSet>\n      </assetSet>\n'
    '    </squadInfo>\n  </squadInfoSet>\n</squad>\n').encode()


def _messages_xml(target: str) -> bytes:
    # The message_set must exist (without it the reader dereferenced null), but it stays EMPTY: each
    # <message> is stored in a small fixed pool, and the client re-downloads the tutorials several
    # times per session; one welcome message ran it out of memory (game abort 0xaa81e3) after a match.
    return ('<?xml version="1.0" encoding="utf-8"?>\n<custom_messages>\n'
            '  <message_set version="1" target="%s" source-language="pt_BR">\n  </message_set>\n'
            '</custom_messages>\n' % target).encode('utf-8')


# ---- JSON bodies -------------------------------------------------------------------------------

def _currencies(coins: int):
    return [{'name': 'COINS', 'funds': coins, 'finalFunds': coins, 'originalPrice': 0},
            {'name': 'POINTS', 'funds': 0, 'finalFunds': 0, 'originalPrice': 0},
            {'name': 'DRAFT_TOKEN', 'funds': 0, 'finalFunds': 0, 'originalPrice': 0}]


def _club_entry(p: dict):
    return {'year': 2014, 'teamId': p['teamId'], 'teamName': p['clubName'], 'clubName': p['clubName'],
            'clubAbbr': p['clubAbbr'], 'clubId': p['teamId'], 'platform': 'ps4', 'assetId': p['badgeId'],
            'badgeId': p['badgeId'], 'seasonId': 1, 'status': 1, 'established': str(p['establishedAt']),
            'divisionOnline': p['divisionOnline'], 'divisionOffline': p['divisionOffline'],
            'lastAccessTime': 1400000000, 'skuAccessList': dict(SKU_ACCESS)}


def _nucleus_id(headers) -> int:
    """The persona the client asks about: Impulsum14 echoes Easw-Session-Data-Nucleus-Id, so the
    client finds its own persona in the list. Falls back to the local account."""
    try:
        return int((headers or {}).get('Easw-Session-Data-Nucleus-Id') or current())
    except (TypeError, ValueError):
        return current()


def _account_info(p: dict, persona_id: int = None):
    persona_id = persona_id or current()
    returning = bool(p['established'])
    clubs = [_club_entry(p)] if p['established'] else []
    persona = {'personaId': persona_id, 'personaName': p['personaName'],
               'returningUser': returning, 'isReturningUser': returning, 'trial': False,
               'userState': '', 'userClubList': clubs}
    return {'personas': [persona], 'userPersonaInfos': []}


def _credits(p: dict):
    c = p['coins']
    return {'credits': c, 'bidTokens': {}, 'currencies': _currencies(c),
            'unopenedPacks': {'preOrderPacks': 0, 'recoveredPacks': 0}, 'futCashBalance': 0}


def _userdata(p: dict):
    return {'isReturningUser': bool(p['established']), 'established': str(p['establishedAt']),
            'divisionOnline': p['divisionOnline'], 'divisionOffline': p['divisionOffline'],
            'coins': p['coins'], 'credits': p['coins'], 'currencies': _currencies(p['coins']),
            'clubName': p['clubName'], 'clubAbbr': p['clubAbbr'],
            'won': p['won'], 'draw': p['draw'], 'loss': p['loss'],
            'userAccountInfo': _account_info(p)}


def _empty_squad(squad_id=0):
    return {'id': squad_id, 'squadId': squad_id, 'squadName': 'Squad 1', 'formation': 'f4231',
            'chemistry': {'chem': 0}, 'rating': 0, 'starRating': 0, 'squadType': 'REGULAR_SQUAD',
            'players': []}


def _pilesize(p: dict):
    return {'entries': [{'key': 1, 'value': 0}, {'key': 2, 'value': 0}, {'key': 3, 'value': 0},
                        {'key': 4, 'value': 0}, {'key': 5, 'value': 0}, {'key': 6, 'value': 0}],
            'pileSizeClientData': [{'pile': 1, 'count': 0, 'maxCount': 100},
                                   {'pile': 2, 'count': 0, 'maxCount': 100}],
            'clubSize': 0, 'consumableCount': 0}


def _hub(p: dict):
    return {'credits': p['coins'], 'currencies': _currencies(p['coins']),
            'divisionOnline': p['divisionOnline'], 'divisionOffline': p['divisionOffline'],
            'userInfo': {'personaId': current(), 'clubName': p['clubName'], 'clubAbbr': p['clubAbbr'],
                         'assetId': p['badgeId'], 'badgeId': p['badgeId'], 'won': p['won'],
                         'draw': p['draw'], 'loss': p['loss'], 'established': str(p['establishedAt']),
                         'credits': p['coins'], 'currencies': _currencies(p['coins']),
                         'unassignedPileSize': 0, 'unopenedPacks': 0},
            'squad': [], 'clubPlayers': [], 'auctionCount': 0, 'tradePile': [], 'watchlist': []}


# ---- club store: inventory, squads (item id = the game's playerid) ------------------------------
# Shapes from Impulsum14 (BuildFullSquadJson / BuildRealPlayerItem). Card data comes from the
# player's own game database (fifa14_fut_packs.player_info).

SQUAD_SLOTS = 23
_PACKS_STATE = {'mtime': 0.0}


def _packs():
    """tools/fifa14_fut_packs.py, reloaded when it changes (the server only hot-reloads this file)."""
    import importlib
    import fifa14_fut_packs
    try:
        mtime = os.path.getmtime(fifa14_fut_packs.__file__)
    except OSError:
        return fifa14_fut_packs
    # The stamp lives on the module itself: this file's own state is lost when it is hot-reloaded.
    if getattr(fifa14_fut_packs, '_loaded_mtime', None) != mtime:
        fifa14_fut_packs = importlib.reload(fifa14_fut_packs)
        fifa14_fut_packs._loaded_mtime = mtime
        print('fut: fifa14_fut_packs.py reloaded', flush=True)
    return fifa14_fut_packs


def _club(p: dict) -> dict:
    p.setdefault('inventory', [])
    p.setdefault('squads', {})
    p.setdefault('activeSquad', 0)
    p.setdefault('actions', [])
    p.setdefault('clientdata', {})
    return p


def _grant_pack_of(p: dict, item_ids) -> None:
    """The first squad the client saves is made of its chosen starter pack: own the whole pack."""
    inv = set(p['inventory'])
    if inv:
        return
    try:
        fifa14_fut_packs = _packs()
        for pack in fifa14_fut_packs.pack_list()['packList']:
            if set(item_ids) & set(pack['squad']):
                p['inventory'] = list(pack['squad'])
                p['starterPack'] = pack['id']
                return
    except Exception as error:  # noqa: BLE001
        print('fut: starter pack lookup failed: %s' % error, flush=True)
    p['inventory'] = list(item_ids)


def _staff_item(s: dict, pile: int) -> dict:
    """A manager or staff card (Impulsum14 BuildManagerItem / BuildStaffItem shape)."""
    item = {'id': s['id'], 'timestamp': int(time.time()), 'formation': 'f442', 'untradeable': False,
            'assetId': s['id'], 'rating': s['rating'], 'itemType': s['type'], 'dream': False, 'resourceId': s['id'],
            'owners': 1, 'discardValue': s['rating'] * 4, 'itemState': 'free', 'cardsubtypeid': s['sub'],
            'lastSalePrice': 0, 'morale': 0, 'fitness': 0, 'injuryType': 'none', 'injuryGames': 0,
            'preferredPosition': '', 'statsList': [], 'lifetimeStats': [], 'training': 0, 'contract': 7,
            'suspension': 0, 'marketDataMinPrice': 150, 'marketDataMaxPrice': 15000000, 'attributeList': [],
            'teamid': 0, 'rareflag': s['rare'], 'playStyle': 0, 'leagueId': 0, 'leagueid': 0, 'assists': 0,
            'lifetimeAssists': 0, 'loyaltyBonus': 1, 'pile': pile, 'loans': 0, 'nation': s['nation'],
            'nationid': s['nation'], 'resourceGameYear': 2014, 'amount': 0}
    if s['type'] in ('physio', 'fitnessCoach'):
        item['attributeList'] = [{'value': s['amount'] if a == s['attr'] else 0, 'index': a} for a in range(7)]
        item['amount'] = s['amount']
        item['statBonus'] = s['amount']
        item['bonus'] = s['posbonus'] if s['type'] == 'fitnessCoach' else s['amount']
    return item


# Equipped club items ("actives"): without them a FUT match loads with no stadium and no kit.
# Defaults = the client's own starter set (icebreaker squadActives / Impulsum14 FutClub defaults).
DEFAULT_ACTIVES = {'stadium': 6200047, 'ball': 8120092, 'homeKit': 6300070, 'awayKit': 6400073, 'badge': 6000070}
ACTIVE_SLOTS = [(800001, 'stadium', 'activeStadium', 10), (800002, 'ball', 'activeBall', 30),
                (800003, 'homeKit', 'activeHomeKit', 9), (800004, 'awayKit', 'activeAwayKit', 9),
                (800005, 'badge', 'activeBadge', 11)]


def _club_item_json(it: dict, item_id: int, state: str, sub: int, pile: int = 7) -> dict:
    kind = it['type']
    out = {'id': item_id, 'timestamp': int(time.time()), 'formation': 'f442', 'untradeable': False,
           'assetId': it['assetId'], 'rating': it['rating'], 'itemType': 'custom' if kind == 'badge' else kind,
           'resourceId': it['resourceId'], 'owners': 1, 'discardValue': 110, 'itemState': state,
           'cardsubtypeid': sub, 'lastSalePrice': 0, 'statsList': [], 'lifetimeStats': [], 'attributeList': [],
           'teamid': it['teamId'], 'rareflag': it['rare'], 'leagueId': 0, 'pile': pile, 'resourceGameYear': 2014,
           'category': it['category']}
    if kind == 'stadium':
        out.update(cardassetid=36, name='', description='StadiumDesc_%d' % it['assetId'],
                   biodescription='StadiumDetailDesc', stadiumid=it['stadiumId'], capacity=30000)
    elif kind == 'ball':
        out.update(cardassetid=37, name='', value=it['rating'], manufacturer='ManufacturerGeneric')
    elif kind == 'kit':
        out.update(year=it['year'])
    else:
        out.update(value=it['rating'], weightrare=it['rare'] * 10, header='Badge')
    return out


CLUB_KINDS = {'equippables': None, 'badge': 'badge', 'kit': 'kit', 'ball': 'ball', 'stadium': 'stadium'}
KIND_SUB = {'stadium': 10, 'ball': 30, 'kit': 9, 'badge': 11}


def _item_state(p: dict, it: dict) -> str:
    act = p.setdefault('actives', dict(DEFAULT_ACTIVES))
    res = it['resourceId']
    for slot, state in (('stadium', 'activeStadium'), ('ball', 'activeBall'), ('homeKit', 'activeHomeKit'),
                        ('awayKit', 'activeAwayKit'), ('badge', 'activeBadge')):
        if act.get(slot) == res:
            return state
    return 'free'


def _club_items_list(p: dict, kind: str, query: dict) -> dict:
    want = CLUB_KINDS.get(kind)
    level = (query.get('level') or '').lower()
    team = int(query.get('team', -1) or -1)
    out = []
    for res, it in sorted(_packs().club_items().items()):
        if want and it['type'] != want:
            continue
        if not _packs().has_card_picture(it) and res not in p.get('inventory', []):
            continue                      # a ball with no card picture (empty card), unless owned
        if level == 'bronze' and it['rating'] >= 65 or level == 'silver' and not 65 <= it['rating'] < 75 \
                or level == 'gold' and it['rating'] < 75:
            continue
        if team != -1 and it.get('teamId') != team:
            continue
        out.append(_club_item_json(it, res, _item_state(p, it), KIND_SUB.get(it['type'], 0)))
    start, count = int(query.get('start', 0) or 0), int(query.get('count', 50) or 50)
    return {'itemData': out[start:start + count]}


def _equip(p: dict, num: int, body: bytes):
    """Equip a club item (stadium, ball, kit, badge) by resource id; None when it is not one."""
    items = _packs().club_items()
    slot_number = ''
    try:
        req = json.loads(body.decode('utf-8')) if body else {}
        slot_number = str(req.get('activateSlotNumber', '') or '')
        if num not in items:
            for entry in req.get('itemData') or []:
                if int(entry.get('id', 0)) in items:
                    num = int(entry['id'])
                    break
    except (ValueError, AttributeError, TypeError):
        pass
    it = items.get(num)
    if not it:
        return None
    kind = it['type']
    slot = 'awayKit' if kind == 'kit' and slot_number == '102' else 'homeKit' if kind == 'kit' else kind
    p.setdefault('actives', dict(DEFAULT_ACTIVES))[slot] = num
    _save(p)
    return {'success': True, 'resourceId': num, 'itemData': [_club_item_json(it, num, _item_state(p, it), KIND_SUB.get(kind, 0))]}


def _actives(p: dict) -> list:
    items = _packs().club_items()
    act = p.setdefault('actives', dict(DEFAULT_ACTIVES))
    out = []
    for item_id, slot, state, sub in ACTIVE_SLOTS:
        it = items.get(act.get(slot, DEFAULT_ACTIVES[slot])) or items.get(DEFAULT_ACTIVES[slot])
        if it:
            out.append(_club_item_json(it, item_id, state, sub))
    return out


def _is_staff(item_id: int) -> bool:
    return item_id in _packs().staff_cards()


# BB_FUT_TEST_CARDS=1: 16 gold players with rareflag 0..15 (shown with the flag as their rating)
# in the unassigned items, to see which card look each rareflag gives.


def _test_cards():
    if os.environ.get('BB_FUT_TEST_CARDS', '') != '1':
        return []
    out = []
    # 16 real gold players (the card comes from the database by resourceId), rareflag 0..15
    _packs().player_info(0)
    golds = sorted((pid for pid, i in _packs()._PLAYERS.items() if i['team'] and 80 <= i['rating'] <= 84))[:16]
    for flag, pid in enumerate(golds):
        item = _player_item(pid, 0)
        item.update(id=8900000000 + flag, rareflag=flag, rating=max(1, flag))
        out.append(item)
    legends = _packs().legend_ids()
    if legends:                                   # and a legend as the server sends it now
        out.append(_player_item(legends[0], 0))
    return out


def _player_item(item_id: int, pile: int = 7) -> dict:
    fifa14_fut_packs = _packs()
    staff = fifa14_fut_packs.staff_cards().get(item_id)
    if staff:
        return _staff_item(staff, pile)
    club = fifa14_fut_packs.club_items().get(item_id)
    if club:  # a stadium, ball, kit or badge bought on the transfer market
        return _club_item_json(club, item_id, 'free', KIND_SUB.get(club['type'], 0), pile)
    pid, kind = _card(item_id)
    info = fifa14_fut_packs.player_info(pid) or {'rating': 60, 'position': 'CM', 'nation': 0, 'team': 0,
                                                  'league': 0, 'stats': [60] * 6}
    if kind == 'if':
        info = dict(info, rating=min(99, info['rating'] + IF_BOOST),
                    stats=[min(99, v + IF_BOOST) for v in info['stats']])
    # cardsubtypeid stays 3 (a player card): other values made the card lose its name, nation
    # and league. The card's look comes from rareflag.
    subtype = 3
    rareflag = {'common': 0, 'rare': 1, 'if': IF_RAREFLAG, 'legend': LEGEND_RAREFLAG}[kind]
    zero = [{'value': 0, 'index': i} for i in range(5)]
    return {'id': item_id, 'timestamp': int(time.time()), 'formation': 'f442', 'untradeable': False,
            'assetId': pid, 'rating': info['rating'], 'itemType': 'player', 'dream': False,
            # the client draws the card from its database by resourceId: always the player's own id
            # (an in-form card differs only by its item id)
            'resourceId': pid, 'owners': 1, 'discardValue': info['rating'] * 4, 'itemState': 'free',
            'cardsubtypeid': subtype, 'lastSalePrice': 0, 'morale': 50, 'fitness': 99, 'injuryType': 'none',
            'injuryGames': 0, 'preferredPosition': info['position'], 'statsList': zero, 'lifetimeStats': zero,
            'training': 0, 'contract': 7, 'suspension': 0, 'marketDataMinPrice': 150,
            'marketDataMaxPrice': 15000000,
            'attributeList': [{'value': v, 'index': i} for i, v in enumerate(info['stats'])],
            'teamid': info['team'], 'rareflag': rareflag,
            'playStyle': 250, 'playstyle': 250,
            'leagueId': info['league'] or 1, 'assists': 0, 'lifetimeAssists': 0, 'loyaltyBonus': 1,
            'pile': pile, 'loans': 0, 'nation': info['nation'], 'resourceGameYear': 2014, 'amount': 0}


def _squad_json(p: dict, sid: int) -> dict:
    sq = p['squads'].get(str(sid), {})
    slots = {int(k): v for k, v in sq.get('slots', {}).items()}
    players, first = [], 0
    for idx in range(max([SQUAD_SLOTS] + [k + 1 for k in slots])):
        item = slots.get(idx, 0)
        if item:
            first = first or item
            players.append({'index': idx, 'loyaltyBonus': 1, 'kitNumber': 0, 'chemistry': 10,
                            'itemData': _player_item(item)})
        else:
            players.append({'index': idx, 'loyaltyBonus': 0, 'kitNumber': 0, 'chemistry': 0, 'itemData': {'id': 0}})
    captain = sq.get('captain') or first
    kick = sq.get('kicktakers') or [{'id': captain, 'index': i} for i in range(5)]
    return {'id': sid, 'valid': True, 'personaId': 0, 'formation': sq.get('formation', 'f442'),
            'rating': sq.get('starRating', 0), 'chemistry': sq.get('chemistry', 0),
            'manager': [_player_item(sq['managerId'], 7) if sq.get('managerId') else {'id': 0, 'itemType': 'manager'}],
            'players': players, 'actives': _actives(p),
            'dreamSquad': False, 'changed': 0, 'squadName': sq.get('squadName', ''),
            'starRating': sq.get('starRating', 0), 'captain': captain, 'kicktakers': kick,
            'squadType': 'REGULAR_SQUAD', 'newSquad': None, 'custom': None}


def _squad_put(p: dict, sid: int, body: bytes) -> None:
    try:
        data = json.loads(body.decode('utf-8')) if body else {}
    except ValueError:
        return
    sq = p['squads'].setdefault(str(sid), {})
    for key in ('squadName', 'formation', 'chemistry', 'starRating', 'captain', 'kicktakers'):
        if key in data:
            sq[key] = data[key]
    mgr = data.get('manager')
    if isinstance(mgr, list) and mgr and isinstance(mgr[0], dict) and 'id' in mgr[0]:
        sq['managerId'] = int(mgr[0].get('id') or 0)
    players = data.get('players')
    if isinstance(players, list) and players:
        slots = {}
        for pl in players:
            item = (pl.get('itemData') or {}).get('id', 0)
            if item:
                slots[str(pl.get('index', 0))] = item
        if slots:
            _grant_pack_of(p, slots.values())
            sq['slots'] = slots
            p['activeSquad'] = sid
    _save(p)


def _club_routes(method: str, path: str, lp: str, query: dict, body: bytes, p: dict):
    """FUT club/squad/actions routes, or None."""
    import re
    _club(p)
    m = re.search(r'/squad/(\d+)$', lp)
    if m:
        sid = int(m.group(1))
        if method == 'PUT':
            _squad_put(p, sid, body)
        else:
            p['activeSquad'] = sid
        return _squad_json(p, sid), '200 OK', 'fut: squad %d (%s)' % (sid, method)
    if lp.endswith('/squad/active'):
        return _squad_json(p, p['activeSquad']), '200 OK', 'fut: active squad'
    if lp.endswith('/squad/list'):
        ids = sorted(int(k) for k in p['squads']) or [0]
        return {'squad': [_squad_json(p, i) for i in ids], 'squadList': [_squad_json(p, i) for i in ids]}, \
            '200 OK', 'fut: squad list'
    if lp.endswith('/hub'):
        # Shape from Impulsum14: clubPlayers is a COUNT, tradePile/watchlist are counter objects,
        # unopenedPacks an object (lists/ints there left the hub frozen mid entry animation).
        c = p['coins']
        hub = {'credits': c, 'currencies': _currencies(c),
               'divisionOnline': p['divisionOnline'], 'divisionOffline': p['divisionOffline'],
               'userInfo': {'personaId': current(), 'clubName': p['clubName'], 'clubAbbr': p['clubAbbr'],
                            'assetId': p['badgeId'], 'badgeId': p['badgeId'], 'won': p['won'],
                            'draw': p['draw'], 'loss': p['loss'], 'established': str(p['establishedAt']),
                            'credits': c, 'currencies': _currencies(c), 'unassignedPileSize': 0,
                            'unopenedPacks': {'preOrderPacks': 0, 'recoveredPacks': 0}},
               'squad': _squad_json(p, p['activeSquad']),
               'clubPlayers': len(p['inventory']), 'auctionCount': 0,
               'tradePile': {'selling': 0, 'sold': 0, 'count': 0, 'notification': 0},
               'watchlist': {'winning': 0, 'count': 0, 'outbid': 0, 'notification': 0}}
        return hub, '200 OK', 'fut: hub (squad %d, %d players)' % (p['activeSquad'], len(p['inventory']))
    if lp.endswith('/pilesize'):
        n = len(p['inventory'])
        return {'entries': [{'key': 1, 'value': 0}, {'key': 2, 'value': 100}, {'key': 3, 'value': 100},
                            {'key': 4, 'value': 100}, {'key': 6, 'value': n}, {'key': 7, 'value': n}],
                'pileSizeClientData': [{'pile': 1, 'count': 0, 'maxCount': 100},
                                       {'pile': 2, 'count': 0, 'maxCount': 100},
                                       {'pile': 6, 'count': n, 'maxCount': 2000},
                                       {'pile': 7, 'count': n, 'maxCount': 100}],
                'clubSize': n, 'consumableCount': 0}, '200 OK', 'fut: pilesize (%d)' % n
    # Create a match (POST .../match {"squadId", "type"}): Impulsum14's shape.
    if lp.endswith('/match') and method == 'POST':
        try:
            req = json.loads(body.decode('utf-8')) if body else {}
        except ValueError:
            req = {}
        sid = int(req.get('squadId', p['activeSquad']) or 0)
        p['matchSeq'] = int(p.get('matchSeq', 0)) + 1
        _save(p)
        mid = p['matchSeq']
        return {'id': mid, 'matchId': mid, 'matchLengthMin': 6, 'matchlength': 6, 'matchDifficulty': 3,
                'startDateTime': int(time.time()), 'squad': _squad_json(p, sid)}, '200 OK', \
            'fut: match %d created (%s)' % (mid, req.get('type', '?'))
    if 'store/transaction' in lp:
        return {'transactionId': 0, 'state': 'NOTRANSACTION', 'packId': 0, 'purchasePackType': ''}, \
            '200 OK', 'fut: store transaction (none)'
    if lp.endswith('/match/ready') or (lp.endswith('/match') and method == 'PUT'):
        return {'startDateTime': int(time.time()), 'squad': _squad_json(p, p['activeSquad'])}, '200 OK', 'fut: match ready'
    kind = (query.get('type') or 'player').lower()
    # Every club item of the card DB is the club's (stadiums, kits, balls, badges): the list by type
    # (Impulsum14 ClubItems: level/league/team filters) and equipping one (item/<resource id>).
    if lp.endswith('/club') and kind in CLUB_KINDS:
        return _club_items_list(p, kind, query), '200 OK', 'fut: club %s' % kind
    m = re.search(r'item/(?:resource/)?(\d+)/?$', lp)
    if m and method in ('PUT', 'POST'):
        equipped = _equip(p, int(m.group(1)), body)
        if equipped is not None:
            return equipped, '200 OK', 'fut: equipped %s' % m.group(1)
    if lp.endswith('/club') and kind in ('player', 'players', 'manager', 'staff', 'headcoach', 'gkcoach',
                                          'physio', 'fitnesscoach'):
        want = {'player': 'player', 'players': 'player'}.get(kind, kind)
        items = []
        for i in p['inventory']:
            it = _player_item(i, 7)
            t = it['itemType'].lower()
            if want == 'player' and t == 'player' or want == 'staff' and t != 'player' or t == want:
                items.append(it)
        items.sort(key=lambda it: -it['rating'])
        start, count = int(query.get('start', 0) or 0), int(query.get('count', 50) or 50)
        return {'itemData': items[start:start + count]}, '200 OK', 'fut: club %s (%d)' % (kind, len(items))
    if '/clientdata/' in lp:
        key = path[path.lower().rindex('/clientdata/') + len('/clientdata/'):]
        if method in ('PUT', 'POST'):
            try:
                p['clientdata'][key] = json.loads(body.decode('utf-8')) if body else {}
            except ValueError:
                p['clientdata'][key] = {}
            _save(p)
            return {}, '200 OK', 'fut: clientdata %s saved' % key
        return p['clientdata'].get(key, {}), '200 OK', 'fut: clientdata %s' % key
    m = re.search(r'/user/action/([a-z0-9_]+)$', lp)
    if m and method == 'POST':
        name = path[-len(m.group(1)):]
        if name not in p['actions']:
            p['actions'].append(name)
            _save(p)
        return {}, '200 OK', 'fut: action %s' % name
    if lp.endswith('/user/action'):
        return {'actions': [{'action': a} for a in p['actions']]}, '200 OK', 'fut: actions %s' % p['actions']
    if lp.endswith('/user/historical') or lp.endswith('/eventfeed') or '/leaderboards/' in lp \
            or '/club/stats/' in lp:
        return {}, '200 OK', 'fut: %s (empty)' % path
    return _progress_routes(method, path, lp, query, body, p)


# ---- progression: match results, seasons, tournaments, store packs (Impulsum14 shapes) ----------

SEASON_ROUNDS = 10
# division -> (championship pts, promotion pts, title pts, championship coins, promotion coins, stay coins)
DIV_REWARDS = {1: (28, 15, 15, 5600, 5300, 2800), 2: (27, 15, 14, 5000, 4700, 2500),
               3: (26, 15, 13, 4500, 4200, 2200), 4: (25, 14, 12, 4000, 3700, 1900),
               5: (24, 13, 11, 3500, 3200, 1600), 6: (23, 13, 10, 3000, 2700, 1300),
               7: (22, 12, 9, 2700, 2400, 1000), 8: (20, 11, 8, 2400, 2100, 800),
               9: (18, 10, 7, 2100, 1800, 500), 10: (12, 9, 6, 1900, 1500, 300)}
# id, name, trophy design (art trophy_<design>_gold/_dark in cards0.big), difficulty, final coins
# (the FUT 14 offline cups; table from Impulsum14, all unlocked here)
CUP_DEFS = [(1, 'Starter Cup', 1100, 1, 300), (2, 'Midlands Invitational', 1104, 2, 500),
            (3, 'Gold Challenge', 1108, 3, 700), (4, 'Quad-League Classic', 1112, 2, 600),
            (5, 'Managers Cup', 1116, 3, 700), (6, 'Bronze International Shield', 1120, 4, 1000),
            (7, 'Trio Showcase', 1124, 2, 300), (8, 'Unified Cup', 1128, 3, 1000),
            (9, 'Pyramid Invitational', 1132, 4, 1000), (10, 'Silver Links Cup', 1136, 3, 700),
            (11, 'Federation Cup', 1140, 4, 200), (12, 'Champions Trophy', 1144, 5, 2500),
            (13, 'Premier Clash', 1148, 3, 1200), (14, 'Ultimate Cup', 1152, 3, 3000)]
CUPS = [(cid, name, diff, coins) for cid, name, _, diff, coins in CUP_DEFS]


def _trophy_json(trophy_id):
    """The trophy item doc (fut/items/pc/<id>.json): the client builds its art name from it; an empty
    {} gave 'trophies/kc/.big' and the cup screen waited for that image forever."""
    if trophy_id >= 8202000:   # season division trophies
        entry = trophy_id - 8202000
        online = entry >= 100
        div = max(1, min(10, entry - 100 if online else entry))
        design, label = 1100 + (10 - div), ('Online Division %d' if online else 'Division %d') % div
        tid = trophy_id
    else:
        tid = trophy_id - 8200000
        design, label = next(((d, n) for c, n, d, _, _ in CUP_DEFS if c == tid), (1100, 'Cup'))
    return {'tournamentId': tid, 'tournamentType': 0, 'assetName': 'trophy_%d_gold' % design,
            'silName': 'trophy_%d_dark' % design, 'locString': [{'lang': 'ENG_US', 'label': label}]}
# id, group, coins, premium, art, gold, silver, bronze  (store packs; every pack has one rare card)
STORE_PACKS = [(100, 'bronze', 400, False, 1, 0, 0, 12), (103, 'bronze', 750, True, 1, 0, 0, 12),
               (200, 'silver', 2500, False, 2, 0, 12, 0), (203, 'silver', 3750, True, 2, 0, 12, 0),
               (300, 'gold', 5000, False, 3, 12, 0, 0), (304, 'gold', 7500, True, 3, 12, 0, 0)]


def _prize(level, pts, coins):
    return {'prizeLevel': level, 'thresholdPoint': pts,
            'awardMappings': [{'timesWon': 1, 'awards': [{'type': 'coin', 'value': coins, 'count': 1}]}]}


def _season_list():
    out = []
    for online, base in ((False, 0), (True, 100)):
        for div in range(10, 0, -1):
            sid = base + div
            champ, promo, title, cc, pc, sc = DIV_REWARDS[div]
            diff = max(1, min(5, (11 - div + 1) // 2))
            out.append({'id': sid, 'seasonId': sid, 'divisionId': div, 'divisionOffline': div, 'divisionOnline': div,
                        'leagueId': div, 'name': ('Online ' if online else '') + 'Division %d' % div, 'title': title,
                        'type': 'online' if online else 'offline', 'active': True,
                        'tournamentId': 8202000 + sid, 'tournamentType': 0, 'trophyResourceId': 8202000 + sid,
                        'numMatches': SEASON_ROUNDS, 'numRounds': SEASON_ROUNDS,
                        'matches': [{'matchId': r, 'round': r, 'matchDifficulty': diff} for r in range(1, SEASON_ROUNDS + 1)],
                        'prizeSet': [_prize('CHAMPIONSHIP', champ, cc), _prize('PROMOTION', promo, pc),
                                     _prize('MAINTENANCE', 0, sc)]})
    return {'seasons': out, 'seasonData': out, 'season': out, 'totalResults': len(out)}


def _cup_catalog(p):
    cups = []
    for cid, name, diff, coins in CUPS:
        cups.append({'id': cid, 'tournamentId': cid, 'tournamentType': 0, 'type': 'offline', 'name': name,
                     'numTeams': 16, 'numRounds': 4, 'numMatches': 4, 'matchlength': 6, 'starttime': 0,
                     'timeUntilStart': 0, 'timeUntilEnd': 31536000, 'trophyResourceId': 8200000 + cid,
                     'trophyUserCount': 0, 'triesMax': 0, 'treeType': 0, 'lock': 'UNLOCKED', 'unlockreq': 0,
                     'nextReset': 0, 'visStart': 0, 'visEnd': 0,
                     'rounds': [{'id': r, 'difficulty': diff, 'rewardMultiplier': 1, 'coins': coins if r == 4 else 0}
                                for r in range(1, 5)],
                     'awardSet': {'awards': [{'awardType': 1, 'value': coins, 'halid': 0}]}})
    return {'tournament': cups}


def _store_packs():
    purchase = []
    for i, (pid, group, coins, premium, art, gold, silver, bronze) in enumerate(STORE_PACKS):
        purchase.append({'id': pid, 'state': 'active', 'type': 'cardpack', 'description': '', 'assetId': art,
                         'coins': coins, 'actionType': 'CREATEPACK', 'productId': '0', 'quantity': -1,
                         'currencies': [{'name': 'COINS', 'funds': coins, 'finalFunds': coins}],
                         'saleType': 'NONE', 'dealType': 'CARDPACK', 'saleId': 0,
                         'displayGroup': {'value': group, 'priority': {'bronze': 0, 'silver': 1, 'gold': 2}[group]},
                         'sortPriority': i, 'limited': False, 'purchaseLimit': 0, 'purchaseCount': 0,
                         'isPremium': premium, 'isSeasonTicketDiscount': False, 'useDefaultImage': True,
                         'purchaseMethod': 'COIN', 'displayGroupAssetId': art, 'lastPurchasedTime': 0,
                         'displayGroupUseDefaultImage': True, 'unopened': False, 'packType': 'CARDPACK',
                         'packContentInfo': {'itemQuantity': gold + silver + bronze, 'goldQuantity': gold,
                                             'silverQuantity': silver, 'bronzeQuantity': bronze,
                                             'rareQuantity': 3 if premium else 1}})
    return {'id': 'cardpack', 'timestamp': int(time.time()), 'purchase': purchase}


def _open_pack(p, pack_id):
    import random
    pack = next((x for x in STORE_PACKS if x[0] == pack_id), STORE_PACKS[0])
    _, group, coins, _, _, gold, silver, bronze = pack
    _charge(p, coins)
    rnd = random.Random()
    tier = 'gold' if gold else 'silver' if silver else 'bronze'
    premium = pack[3]
    picks = _packs().draw_players(rnd, tier, gold + silver + bronze)
    # More rares (premium packs: about half rare), and now and then an in-form or a legend.
    pool = [pid for pid in _packs().draw_players(rnd, tier, 60, exclude=set(picks))
            if _is_rare(pid, _rating(pid))]
    legends = _packs().legend_ids() if tier == 'gold' else []
    for i, pid in enumerate(picks):
        roll = rnd.random()
        if legends and roll < (0.06 if premium else 0.02):      # each card of a gold pack: 6% (premium) or 2% a legend
            picks[i] = rnd.choice(legends)
        elif roll < (0.12 if premium else 0.05):
            picks[i] = pid + IF_BASE
        elif pool and not _is_rare(pid, _rating(pid)) and rnd.random() < (0.5 if premium else 0.25):
            picks[i] = pool.pop()
    picks = list(dict.fromkeys(picks))
    owned = set(p['inventory']) | set(p.setdefault('pending', []))
    dupes = [i for i in picks if i in owned]
    p['pending'] = list(dict.fromkeys(p['pending'] + [i for i in picks if i not in owned]))
    _save(p)
    items = [_player_item(i, 0) for i in picks]
    c = p['coins']
    return {'duplicateItemIdList': [{'itemId': i, 'duplicateItemId': i} for i in dupes] or None,
            'itemIdList': picks, 'itemList': items, 'numberItems': len(picks), 'purchasedPackId': pack_id,
            'entitlementQuantities': None, 'awardSetIds': [], 'coins': c, 'credits': c, 'currencies': _currencies(c)}


def _match_end(p, method, body):
    import re
    text = body.decode('utf-8', 'replace') if body else ''
    m = re.search(r'"endReason"\s*:\s*"([^"]*)"', text)
    reason = (m.group(1) if m else '').upper()
    g = re.search(r'"myMatchStats"\s*:\s*\{[^}]*"goals"\s*:\s*(\d+)', text)
    goals = int(g.group(1)) if g else 0
    win, draw, dnf = reason == 'WIN', reason in ('DRAW', 'TIE'), reason == 'DNF'
    coins = (500 if win else 300 if draw else 200) + goals * 20
    if method in ('PUT', 'POST'):
        p['coins'] += coins
        if not dnf:
            key = 'won' if win else 'draw' if draw else 'loss'
            p[key] = p.get(key, 0) + 1
        _save(p)
    c = p['coins']
    return {'allCoins': c, 'matchCoins': coins, 'seasonCoins': c, 'tournamentCoins': 0, 'boostConis': 0,
            'boostCountLeft': 0, 'participationAward': coins, 'matchCoinPartials': [], 'matchCoinMultipliers': [],
            'matchParamsKeyValues': {}, 'endReason': 'FT', 'credits': c, 'coins': c, 'currencies': _currencies(c),
            'userData': {'credits': c, 'coins': c}}, '+%d coins (%s, %d goals)' % (coins, reason or '?', goals)


def _progress_routes(method, path, lp, query, body, p):
    import random
    if '/match/end' in lp or 'destroymatch' in lp:
        out, note = _match_end(p, method, body)
        return out, '200 OK', 'fut: match end ' + note
    if '/season' in lp or '/division/' in lp:
        if 'reset' in lp:
            return {'offlineDivision': p['divisionOffline']}, '200 OK', 'fut: season reset'
        if 'season/history' in lp:
            return {'seasons': [], 'totalResults': 0}, '200 OK', 'fut: season history'
        if lp.endswith('/user') or 'season/user' in lp:
            if method in ('PUT', 'POST') and body:
                try:
                    p['seasonSave'] = json.loads(body.decode('utf-8'))
                    _save(p)
                except ValueError:
                    pass
            return {'divisionId': p['divisionOffline'], 'round': 1, 'seasonId': -1}, '200 OK', 'fut: season user'
        if '/squad/unlock' in lp:
            return {}, '200 OK', 'fut: season squad unlock'
        return _season_list(), '200 OK', 'fut: season list'
    if 'tournament' in lp or lp.endswith('/teams'):
        if lp.endswith('/teams') or 'tournamentteams' in lp:
            teams = _packs().club_teams(random.Random(int(query.get('groupId', 1) or 1)), 15)
            return {'team': teams, 'teams': teams, 'teamIds': teams, 'teamId': teams, 'entries': teams,
                    'list': teams, 'data': teams, 'results': teams, 'totalResults': len(teams)}, \
                '200 OK', 'fut: tournament teams'
        if 'tournament/user' in lp:
            runs = p.setdefault('tournaments', {})
            tail = lp.rstrip('/').rsplit('/', 1)[-1]
            req = {}
            if method in ('POST', 'PUT') and body:
                try:
                    req = json.loads(body.decode('utf-8'))
                except ValueError:
                    req = {}
            tid = int(tail) if tail.isdigit() else int(req.get('tournamentId') or 0)
            if '/delete/' in lp or method == 'DELETE':
                # ut/delete/<sku>/tournament/user: the run ends (a lost knockout match). It used to
                # be saved as a new run instead.
                if not tid:
                    try:
                        tid = int(query.get('tournamentId') or query.get('id') or 0)
                    except ValueError:
                        tid = 0
                gone = [str(tid)] if tid else list(runs)
                for k in gone:
                    runs.pop(k, None)
                _save(p)
                return {}, '200 OK', 'fut: tournament run deleted (%s)' % (', '.join(gone) or '-')
            if tid:
                if method in ('POST', 'PUT'):
                    run = {'tournamentId': tid, 'round': int(req.get('round', 1) or 1),
                           'dataVersion': int(req.get('dataVersion', 1) or 1),
                           'tournamentData': req.get('tournamentData', ''),
                           'progressDataVersion': int(req.get('progressDataVersion', 1) or 1),
                           'progressData': req.get('progressData', '')}
                    runs[str(tid)] = run
                    _save(p)
                    return run, '200 OK', 'fut: tournament %d saved (round %d)' % (tid, run['round'])
                # A saved run is not offered back (BB_FUT_TOURNAMENT_RESUME=1 does): the server never
                # learns the round results or an elimination, so a run resumed later was the one of
                # its first match, and the club screens then crashed (CardsDLL, read of 0, code 3)
                # or waited forever after the match. Every tournament starts from its first round.
                if os.environ.get('BB_FUT_TOURNAMENT_RESUME') == '1':
                    return runs.get(str(tid), {'tournamentId': tid}), '200 OK', 'fut: tournament %d' % tid
                return {'tournamentId': tid}, '200 OK', 'fut: tournament %d (new run)' % tid
            if method in ('POST', 'PUT'):
                return {}, '200 OK', 'fut: tournament user post'
            listed = [int(k) for k in runs] if os.environ.get('BB_FUT_TOURNAMENT_RESUME') == '1' else []
            return {'tournamentId': listed}, '200 OK', 'fut: tournament user list (%d)' % len(listed)
        if '/schedule' in lp:
            return {'schedule': []}, '200 OK', 'fut: tournament schedule'
        if method in ('POST', 'PUT'):
            return {'tournament': []}, '200 OK', 'fut: tournament post'
        return _cup_catalog(p), '200 OK', 'fut: tournament catalog'
    if 'purchasegroup' in lp:
        return _store_packs(), '200 OK', 'fut: store packs'
    if '/purchased/items' in lp:
        if method == 'POST':
            try:
                pack_id = int(json.loads(body.decode('utf-8')).get('packId', 100))
            except (ValueError, AttributeError):
                pack_id = 100
            out = _open_pack(p, pack_id)
            return out, '200 OK', 'fut: pack %d opened (%d players, %d coins left)' % (
                pack_id, out['numberItems'], p['coins'])
        pend = p.setdefault('pending', [])
        items = [_player_item(i, 0) for i in pend] + _test_cards()
        return {'duplicateItemIdList': None, 'itemData': items}, '200 OK', \
            'fut: pending items (%d)' % len(items)
    if lp.endswith('/item') and method == 'PUT':
        try:
            req = json.loads(body.decode('utf-8'))
        except ValueError:
            req = {}
        done = []
        for it in req.get('itemData', []):
            iid = it.get('id')
            if iid and iid not in p['inventory']:
                p['inventory'].append(iid)
            if iid in p.setdefault('pending', []):
                p['pending'].remove(iid)
            done.append({'id': iid, 'pile': it.get('pile', 'club'), 'success': True})
        _save(p)
        return {'itemData': done}, '200 OK', 'fut: %d item(s) moved' % len(done)
    if lp.endswith('/transfermarket'):
        auctions = _market_search(query)
        return {'errorState': None, 'credits': p['coins'], 'auctionInfo': auctions, 'duplicateItemIdList': None,
                'bidTokens': {}}, '200 OK', 'fut: transfer market %s -> %d' % (dict(query), len(auctions))
    # FIFA 14 buys with POST trade/<id>/offer {"bid":N}; /bid kept for other clients.
    m = re.search(r'/trade/(\d+)/(bid|offer)$', lp)
    if m and method in ('PUT', 'POST'):
        return _market_buy(p, int(m.group(1)), body)
    if '/trade/status' in lp:
        ids = [int(x) for x in re.findall(r'\d+', query.get('tradeIds', ''))]
        won = p.setdefault('wonTrades', {})
        return {'auctionInfo': [_auction(t - TRADE_BASE, str(t) in won, won.get(str(t), 0))
                                for t in ids if t > TRADE_BASE], 'duplicateItemIdList': None,
                'errorState': None, 'credits': p['coins'], 'bidTokens': {}}, '200 OK', 'fut: trade status'
    if '/watchlist' in lp:
        return {'auctionInfo': [], 'total': 0, 'duplicateItemIdList': [], 'errorState': None,
                'credits': p['coins'], 'bidTokens': {}}, '200 OK', 'fut: watchlist (empty)'
    if lp.endswith('/tradepile'):
        return {'errorState': None, 'credits': p['coins'], 'auctionInfo': [], 'currencies': _currencies(p['coins']),
                'duplicateItemIdList': [], 'bidTokens': None, 'maxAuctionsAllowed': 30,
                'maximumTradePileSize': 100, 'total': 0}, '200 OK', 'fut: trade pile (empty)'
    return None


# ---- transfer market: the game's own players, sold by "FUT" at a buy-now price by rating ----------
TRADE_BASE = 900000000
ZONES = {'defense': {'GK', 'CB', 'LB', 'RB', 'LWB', 'RWB'}, 'midfield': {'CDM', 'CM', 'CAM', 'LM', 'RM'},
         'attacker': {'ST', 'CF', 'LW', 'RW'}}


def _price(rating):
    raw = 150 * 1.25 ** max(0, rating - 55)
    step = 50 if raw < 1000 else 100 if raw < 10000 else 1000
    return int(max(150, round(raw / step) * step))


def _rating(item_id):
    s = _packs().staff_cards().get(item_id) or _packs().club_items().get(item_id)
    if s:
        return s['rating']
    pid, kind = _card(item_id)
    rating = (_packs().player_info(pid) or {'rating': 60})['rating']
    return min(99, rating + IF_BOOST) if kind == 'if' else rating


def _auction(pid, won=False, amount=0):
    price = _price(_rating(pid))
    return {'tradeId': TRADE_BASE + pid, 'itemData': _player_item(pid, 0),
            'tradeState': 'closed' if won else 'active', 'expires': 0 if won else 3600,
            'buyNowPrice': price, 'startingBid': max(150, price // 2), 'currentBid': amount if won else 0,
            'offers': 0, 'watched': False, 'bidState': 'highest' if won else 'none', 'sellerName': 'FUT',
            'sellerEstablished': 2013, 'sellerId': 1, 'confidenceValue': 100}


# Market search "type" -> club item kind (None: every club item).
MARKET_CLUB_TYPES = {'stadium': 'stadium', 'ball': 'ball', 'kit': 'kit', 'badge': 'badge', 'custom': 'badge',
                     'clubinfo': None, 'clubitem': None, 'clubitems': None, 'equippables': None}


def _market_search(q):
    import random
    packs = _packs()
    packs.player_info(0)
    lev = (q.get('lev') or '').lower()
    lo, hi = packs.TIERS.get(lev, (1, 99))
    pos, zone = q.get('pos', '').upper(), q.get('zone', '').lower()

    def as_int(key):
        try:
            return int(q.get(key) or -1)
        except ValueError:
            return -1
    nat, leag, team = as_int('nat'), as_int('leag'), as_int('team')
    maxb = as_int('maxb')
    found = []
    # Club items (the "Club items" search: stadiums, balls, kits, badges). Before, every type but
    # staff listed players.
    kind = MARKET_CLUB_TYPES.get((q.get('type') or '').lower(), '')
    if kind != '':
        team = as_int('team')
        for res, it in packs.club_items().items():
            if kind and it['type'] != kind or not lo <= it['rating'] <= hi:
                continue
            if not packs.has_card_picture(it):
                continue                  # a ball with no card picture would sell as an empty card
            if team >= 0 and it.get('teamId') != team or maxb > 0 and _price(it['rating']) > maxb:
                continue
            found.append(res)
        random.Random(str(sorted(q.items()))).shuffle(found)
        start = max(0, as_int('start'))
        num = as_int('num') if as_int('num') > 0 else 16
        return [_auction(res) for res in found[start:start + num]]
    if (q.get('type') or '').lower() == 'staff':
        cat = (q.get('cat') or '').lower()
        for sid, s in packs.staff_cards().items():
            if cat and s['type'].lower() != cat or not lo <= s['rating'] <= hi:
                continue
            if nat >= 0 and s['nation'] != nat or maxb > 0 and _price(s['rating']) > maxb:
                continue
            found.append(sid)
        random.Random(str(sorted(q.items()))).shuffle(found)
        start = max(0, as_int('start'))
        num = as_int('num') if as_int('num') > 0 else 16
        return [_auction(sid) for sid in found[start:start + num]]
    for pid, i in packs._PLAYERS.items():
        if not (i['team'] or i.get('legend')) or not lo <= i['rating'] <= hi:
            continue
        if pos and i['position'] != pos or zone in ZONES and i['position'] not in ZONES[zone]:
            continue
        if nat >= 0 and i['nation'] != nat or leag >= 0 and i['league'] != leag or team >= 0 and i['team'] != team:
            continue
        if maxb > 0 and _price(i['rating']) > maxb:
            continue
        found.append(pid)
        # an in-form version of one rare player in eight (rating + IF_BOOST, priced as such)
        if _is_rare(pid, i['rating']) and pid % 8 == 0 and lo <= min(99, i['rating'] + IF_BOOST) <= hi:
            if not (maxb > 0 and _price(min(99, i['rating'] + IF_BOOST)) > maxb):
                found.append(pid + IF_BASE)
    # A player searched by name: the client sends maskedDefId (the player's base id; every card of
    # him: normal, in-form) or definitionId (one exact card). They used to be ignored, so a name
    # search listed random players.
    masked, definition = as_int('maskedDefId'), as_int('definitionId')
    if masked > 0 or definition > 0:
        base = masked if masked > 0 else definition % IF_BASE
        info = packs.player_info(base)
        found = []
        if info and lo <= info['rating'] <= hi:
            found.append(base)
        boosted = min(99, (info or {}).get('rating', 0) + IF_BOOST)
        if info and not info.get('legend') and lo <= boosted <= hi:
            found.append(base + IF_BASE)          # his in-form card too
        if definition > 0:
            found = [x for x in found if x == definition]
        found = [x for x in found if not (maxb > 0 and _price(_rating(x)) > maxb)]
    if (q.get('rare') or q.get('rarity') or '').strip():
        # a rarity filter (rare / special): only rare, in-form and legend cards
        found = [x for x in found if _card(x)[1] != 'common']
    random.Random(str(sorted(q.items()))).shuffle(found)
    start = max(0, as_int('start'))
    num = as_int('num') if as_int('num') > 0 else 16
    return [_auction(pid) for pid in found[start:start + num]]


def _market_buy(p, trade_id, body):
    pid = trade_id - TRADE_BASE
    try:
        bid = int(json.loads(body.decode('utf-8')).get('bid', 0))
    except (ValueError, AttributeError):
        bid = 0
    price = _price(_rating(pid))
    amount = min(bid, price) if bid else price
    if amount > p['coins']:
        return {'errorState': 'NOT_ENOUGH_CREDIT', 'credits': p['coins'], 'auctionInfo': []}, \
            '470 Not Enough Credit', 'fut: buy %d refused (coins)' % pid
    _charge(p, amount)
    if pid not in p['inventory'] and pid not in p.setdefault('pending', []):
        p['pending'].append(pid)
    p.setdefault('wonTrades', {})[str(trade_id)] = amount   # trade/status reports it as won
    _save(p)
    return {'auctionInfo': [_auction(pid, True, amount)], 'credits': p['coins'], 'currencies': _currencies(p['coins']),
            'bidTokens': {}, 'duplicateItemIdList': None, 'errorState': None}, '200 OK', \
        'fut: bought %d for %d (%d left)' % (pid, amount, p['coins'])


# ---- POW (EAS FC: catalogue, XP level, news, challenges; powdll) --------------------------------
# Shapes from Impulsum14's PowBody. An empty {} for the catalogue item list made the client re-ask
# it every few ms, so each route returns the shape it parses. Order matters (first match wins).

def _pow(method: str, path: str, lp: str, query: dict):
    p = profile()
    note = 'pow: %s %s' % (method, path)
    if lp.endswith('/auth'):
        now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        return {'lastOnlineTime': now, 'serverTime': now, 'sid': sid_for(current())}, '200 OK', 'pow: auth -> session id'
    if '/healthcheck' in lp:
        return {'status': 'ok'}, '200 OK', note
    if '/lvl/weight' in lp:
        return {'level': 1, 'xp_per_level': 100}, '200 OK', note
    if '/lvl/user' in lp:
        return {'level': 1, 'leveledUp': False, 'xp': 0, 'xpGained': 0, 'xpLoyalty': 0, 'challengesDone': 0,
                'xpCapCurrLevel': 0, 'xpCapNextLevel': 100, 'funds': [], 'notifications': [],
                'tier_gp': 'businessunit', 'tier_tp': 'fifa'}, '200 OK', note
    if '/bank/user/account' in lp:
        return {'currency': 'COINS', 'balance': p['coins']}, '200 OK', note
    if '/bank/currency' in lp and 'cap/info' in lp:
        return {'currency': 'pow_funds', 'cap': 1000000}, '200 OK', note
    if '/bank/' in lp:
        return {'currencies': [{'currency': 'pow_funds', 'funds': 0, 'fundsCapInfo': [
            {'period': 'daily', 'fundsEarned': 0}, {'period': 'weekly', 'fundsEarned': 0}]}]}, '200 OK', note
    if 'catalog/list' in lp:
        return {'catalogs': [{'catalogId': 1, 'name': 'FIFA 14 Store'}]}, '200 OK', note
    if '/store/' in lp and 'catalog' in lp:
        return {'catalogId': 1, 'name': 'FIFA 14 Store', 'items': []}, '200 OK', note
    if '/store/gift' in lp:
        return {'gifts': []}, '200 OK', note
    if '/store/' in lp:
        return {'items': []}, '200 OK', note
    if '/inventory/item' in lp:
        return [], '200 OK', note
    if '/chal/' in lp:
        return {'challenges': []}, '200 OK', note
    club = {'clubId': p['teamId'], 'clubName': p['clubName'], 'leagueId': 0, 'globalLeagueId': 0, 'division': 1}
    if '/pfyc/' in lp and lp.endswith('/info'):
        return dict(club, newDivision=1, prevLeagueId=0), '200 OK', note
    if '/pfyc/schedule' in lp:
        return {'schedule': []}, '200 OK', note
    if '/pfyc/user/club' in lp:
        return club, '200 OK', note
    if '/pfyc/user' in lp:
        try:
            nuc = int(query.get('friendtiertp') or current())
        except ValueError:
            nuc = current()
        return {'users': [{'nucId': nuc, 'clubId': p['teamId'], 'assetId': p['badgeId'], 'badgeId': p['badgeId'],
                           'pendingClubId': 0, 'numChangesAllowed': 0, 'leagueId': 0,
                           'globalLeagueId': 0}]}, '200 OK', note
    if '/lb/' in lp:
        return {'entries': []}, '200 OK', note
    if '/communication/' in lp:
        return {'communications': []}, '200 OK', note
    if '/mm/' in lp and 'message/list' in lp:
        return {'messageList': [], 'messagesAvailable': 0, 'messagesRead': 0, 'promoUpdate': []}, '200 OK', note
    if '/user/friends' in lp:
        return {'friends': []}, '200 OK', note
    return {}, '200 OK', note + ' (empty)'


# ---- routing -----------------------------------------------------------------------------------

def _establish(p: dict, body: bytes) -> None:
    data = {}
    try:
        data = json.loads(body.decode('utf-8')) if body else {}
    except ValueError:
        data = {}
    name = data.get('clubName') or data.get('name') or p['clubName'] or 'Meu Clube'
    abbr = data.get('clubAbbr') or data.get('abbr') or p['clubAbbr'] or (name[:3].upper() or 'FUT')
    p['clubName'], p['clubAbbr'] = str(name)[:40], str(abbr)[:5]
    if not p['established']:
        p['established'] = True
        p['establishedAt'] = int(time.time())
    _save(p)


def handle(method: str, path: str, query: dict, headers, body: bytes, peer: str = ''):
    """Return a FUT JSON body + optional status, or None when the path is not a FUT route.

    Returns a tuple (body_obj_or_str, status, log_note). The server formats the HTTP response and
    adds the FUT session headers.
    """
    lp = path.lower()
    _CURRENT['peer'] = peer
    # Whose club: the FUT/POW login names the persona; every other request is matched to it.
    if lp.endswith('/auth') and body:
        try:
            login = json.loads(body.decode('utf-8', 'replace'))
            pid = int(login.get('nucleusPersonaId') or login.get('nuc') or 0)
        except (ValueError, TypeError, AttributeError):
            pid = 0
        if pid:
            name = str(login.get('nucleusPersonaDisplayName') or '')
            _remember(pid, name, peer)
            _CURRENT['pid'], _CURRENT['name'] = pid, name or 'Player'
    else:
        _CURRENT['pid'], _CURRENT['name'] = _who(headers, peer)
    # Live roster update index (ROSTERUPDATE_URL = .../2014/rosterupdate). The menu downloads it before
    # Ultimate Team opens (DownloadFUTRosterUpdateInfo -> RosterXMLDownloadedSuccess/Fail); a 404 made it
    # give up. Version 0 everywhere = "nothing newer than the rosters on the disc": nothing to download,
    # and no EA roster data is served.
    if lp.endswith('/rosterupdate') or lp.endswith('rosterupdate.xml'):
        return ROSTER_UPDATE_XML, '200 OK', 'roster: update index (no newer rosters)'
    if '/pow/' in lp:
        return _pow(method, path, lp, query)
    # Dynamic messages (XML, FifaOnline::TutorialReceiveMsg): custom_messages > message_set
    # (version, target fut-tutorial | fut-locstrings) > message (platform all: heading, body, ...).
    # A JSON {} here made the tutorial reader dereference a missing message set and crash.
    m = re.search(r'/dynamicmessages/fut/items/pc/(\d+)\.json$', lp)
    if m and int(m.group(1)) >= 8200000:
        return _trophy_json(int(m.group(1))), '200 OK', 'fut: trophy item %s' % m.group(1)
    if '/dynamicmessages/fut/items/' in lp:
        # EA's CDN art (trophy/player images): not served; a clean 404 lets the client fall back
        # to the art on the disc.
        return b'Not Found', '404 Not Found', 'fut: CDN item %s -> 404' % path
    if '/dynamicmessages/' in lp and ('/tutorials/' in lp or '/loc/' in lp):
        target = 'fut-tutorial' if '/tutorials/' in lp else 'fut-locstrings'
        return _messages_xml(target), '200 OK', 'fut: messages %s (%s)' % (path, target)
    # Starter packs ("icebreaker"), generated from the player's own game database.
    if lp.endswith('icebreakerpacklist.json'):
        fifa14_fut_packs = _packs()
        data = fifa14_fut_packs.pack_list()
        return data, '200 OK', 'fut: icebreaker pack list (%d packs)' % len(data['packList'])
    # Only claim paths that look like the FUT web service.
    if not any(s in lp for s in ('/fifa14/', '/ut/', '/rs4', '/fut/', 'accountinfo')):
        return None
    p = profile()
    if body and method in ('POST', 'PUT'):
        print('fut: %s %s body: %s' % (method, path, body[:600].decode('utf-8', 'replace')), flush=True)
    club = _club_routes(method, path, lp, query, body, p)
    if club is not None:
        return club

    # Session auth: the client posts an auth code and expects a session id (X-UT-SID).
    if lp.endswith('/auth') and ('rs4' in lp or '/ut' in lp or 'fifa14' in lp):
        return {'sid': sid_for(current())}, '200 OK', 'fut: auth -> session id of persona %d (%s)' % (current(), current_name())

    if lp.endswith('/accountinfo'):
        pid = _nucleus_id(headers)
        note = 'fut: accountinfo persona %d (%s)' % (pid, 'returning' if p['established'] else 'NEW user, no club')
        return {'userAccountInfo': _account_info(p, pid)}, '200 OK', note

    # Credits / bank balance.
    if lp.endswith('/user/credits') or lp.endswith('/credits'):
        return _credits(p), '200 OK', 'fut: credits %d' % p['coins']
    if lp.endswith('/bank/user/account'):
        return {'currency': 'COINS', 'balance': p['coins']}, '200 OK', 'fut: bank balance'

    # Create / rename the club (POST carries clubName); establishing it leaves STATE_WELCOME.
    if method == 'POST' and (lp.endswith('/user/club') or lp.endswith('/user') or lp.endswith('/userdata')):
        _establish(p, body)
        return _userdata(p), '200 OK', 'fut: club established "%s" (%s)' % (p['clubName'], p['clubAbbr'])

    # Read user data: a not-yet-established club returns the 465 Tutorial status (start the setup).
    if lp.endswith('/user') or lp.endswith('/userdata'):
        status = '200 OK' if p['established'] else '465 Tutorial'
        return _userdata(p), status, 'fut: userdata (%s)' % ('ok' if p['established'] else 'TUTORIAL')

    # Squad.
    if lp.endswith('/squad/list'):
        return {'squadList': [_empty_squad(0)], 'squad': []}, '200 OK', 'fut: squad list'
    if lp.endswith('/squad/active') or '/squad/' in lp:
        return _empty_squad(0), '200 OK', 'fut: squad'

    # Club inventory (players, consumables, badges, kits, ...).
    if '/club/consumables' in lp or lp.endswith('/club') or '/club?' in path or lp.endswith('/purchased/items'):
        return {'itemData': [], 'duplicateItemIdList': []}, '200 OK', 'fut: club/items (empty)'
    if lp.endswith('/clubuser'):
        return {'user': [{'personaId': current(), 'clubName': p['clubName'], 'clubAbbr': p['clubAbbr'],
                          'teamId': p['teamId'], 'badge': p['badgeId']}]}, '200 OK', 'fut: clubuser'

    if lp.endswith('/pilesize'):
        return _pilesize(p), '200 OK', 'fut: pilesize'
    if lp.endswith('/hub'):
        return _hub(p), '200 OK', 'fut: hub'

    # FUT client settings (Impulsum14): clubCreateThreshold & co. An empty {} left club creation stuck.
    if lp.endswith('/settings'):
        return {'configs': [{'value': 1, 'type': 'tokenRedemptionEnabled'},
                            {'value': 1, 'type': 'fifaPointsCancelTransactionFix'},
                            {'value': 5, 'type': 'clubCreateThreshold'},
                            {'value': 90, 'type': 'getOperationTimeoutSec'},
                            {'value': 100, 'type': 'maximumTradePileSize'}]}, '200 OK', 'fut: settings'
    # Security question ("phishing"): this device is trusted; any answer is accepted.
    if lp.endswith('/trusteddevice'):
        return {'changed': False, 'exists': True, 'locked': False, 'trusted': True}, '200 OK', 'fut: trusted device'
    if '/match/reset' in lp:
        c = p['coins']
        return {'allCoins': c, 'credits': c, 'coins': c, 'currencies': _currencies(c)}, '200 OK', 'fut: match reset'
    # Known-but-no-op (keep the client moving): pin events, shards, messages, item lists.
    if lp.endswith('/pin') or '/pin/' in lp:
        return {}, '200 OK', 'fut: %s (noop)' % path
    if lp.endswith('/shards') or lp.endswith('/shards/v2'):
        return {'shards': [{'shardId': 1, 'clientFacingIpPort': '127.0.0.1:40443',
                            'skus': list(SKU_ACCESS)}]}, '200 OK', 'fut: shards'
    if lp.endswith('/usermassinfo'):
        return {'userInfo': {'feature': {'trade': 1, 'draft': 1, 'sbc': 1}}}, '200 OK', 'fut: usermassinfo'
    if lp.endswith('/item') or '/item?' in path or lp.endswith('/tradepile') or lp.endswith('/watchlist'):
        return {'itemData': []}, '200 OK', 'fut: %s (empty list)' % path
    if lp.endswith('/activemessage') or lp.endswith('/message'):
        return [], '200 OK', 'fut: messages (none)'

    # Unknown FUT path: a logged empty 200 (never 404 -> the client stalls). The log shows it so a
    # real handler can be added.
    return {}, '200 OK', 'fut: UNHANDLED %s %s -> empty 200' % (method, path)
