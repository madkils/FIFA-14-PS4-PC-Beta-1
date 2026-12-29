#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""UFC 3 online server for playing with a friend (run by the player who hosts).

Provides the redirector and local Nucleus endpoints. Blaze login and matchmaking are under
development; successful HTTP authentication alone does not establish an online game.

    python3 tools/ufc3_server.py [--ports 42230,443,80,10041]
"""
import argparse
import asyncio
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from blaze_tdf import *  # noqa: E402,F403
import blaze_tdf  # noqa: E402
blaze_tdf.FRAME12 = True  # fifa14 uses the older 12-byte Blaze packet header
import ufc3_games  # noqa: E402
import fifa14_games  # noqa: E402
import fifa14_presence  # noqa: E402
from ufc3_auth import CLIENT_ID, SERVER_ID, IdentityStore, user_authenticated, post_auth, user_added, user_updated, telemetry_config

IDENTITIES = IdentityStore()
ONLINE = {}  # blaze id -> account, one entry per connected game
CONNECTIONS = {}  # blaze id -> current writer


def stamp():
    return datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3]


def describe(data: bytes) -> str:
    if data[:1] == b'\x16' and data[1:2] == b'\x03':
        return f'TLS handshake (version 3.{data[2]})'
    head = data.split(b'\r\n', 1)[0]
    if head[:4] in (b'GET ', b'POST', b'HEAD', b'PUT ') :
        return 'HTTP ' + head.decode('latin-1')
    return 'binary'


REDIRECTOR_PORT = 42230
FIFA14_REDIRECTOR_PORT = 42127  # fifa14: its gosredirector port
DEFAULT_PSN_ID = 1000000001     # fifa14 local account when no PSN id header is present
ADDRESS_ACCOUNTS = {}           # (client ip, server ip) -> the account that game copy logged in as
BLAZE_PORT = 10041
MAX_HTTP_BODY = 1024 * 1024
RAW_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'out', 'blaze-raw')


async def close_writer(writer):
    writer.close()
    try:
        await writer.wait_closed()
    except ConnectionError:
        pass  # a client crash/reset must not raise a second server exception


async def read_http_request(reader: asyncio.StreamReader) -> bytes:
    """TCP may split headers and the body into arbitrary packets on either host platform."""
    head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), timeout=15)
    lengths = []
    for line in head.split(b'\r\n')[1:]:
        key, sep, value = line.partition(b':')
        if sep and key.strip().lower() == b'content-length':
            lengths.append(int(value.strip()))
        if sep and key.strip().lower() == b'transfer-encoding':
            raise ValueError('transfer encoding is not supported')
    if len(set(lengths)) > 1:
        raise ValueError('conflicting content lengths')
    length = lengths[0] if lengths else 0
    if not 0 <= length <= MAX_HTTP_BODY:
        raise ValueError('HTTP body exceeds limit')
    body = await asyncio.wait_for(reader.readexactly(length), timeout=15) if length else b''
    return head + body


def server_instance_xml(host_ip: str) -> bytes:
    """The redirector's answer: the Blaze server, without TLS (secure 0)."""
    ip_number = sum(int(part) << (8 * (3 - i)) for i, part in enumerate(host_ip.split('.')))
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<serverinstanceinfo>
  <address member="0">
    <valu>
      <hostname>{host_ip}</hostname>
      <ip>{ip_number}</ip>
      <port>{BLAZE_PORT}</port>
    </valu>
  </address>
  <secure>0</secure>
  <trialservicename></trialservicename>
  <defaultdnsaddress>0</defaultdnsaddress>
</serverinstanceinfo>
""".encode()


def advertised(local_ip: str) -> str:
    """The address the server gives the game for its own services. Testing only:
    BB_SERVER_ADVERTISE puts a relay in front of the server (e.g. a latency proxy)."""
    return os.environ.get('BB_SERVER_ADVERTISE') or local_ip


async def redirector(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    peer = writer.get_extra_info('peername')
    local = advertised(writer.get_extra_info('sockname')[0])
    # fifa14's gosredirector speaks the (older, 2013) binary Blaze protocol, not HTTP: a 12-byte
    # header [size u16][component u16][command u16][error u16][type u8][msgNum u24] then TDF.
    # The game sends ServerInstanceRequest (component 5, command 1); answer with the Blaze server.
    head = await asyncio.wait_for(reader.readexactly(12), timeout=15)
    size, comp, cmd, err, mtype = struct.unpack('>HHHHB', head[:9])
    msgnum = int.from_bytes(head[9:12], 'big')
    body = await asyncio.wait_for(reader.readexactly(size), timeout=15) if size else b''
    print(f'{stamp()} redirector: Blaze comp {comp:#x} cmd {cmd:#x} ({size} B TDF) from {peer[0]}', flush=True)
    if comp == 5 and cmd == 1:
        ip = sum(int(p) << (8 * (3 - i)) for i, p in enumerate(local.split('.')))
        # ServerInstanceInfo: ADDR (ServerAddress union, IP address) + SECU (not secure)
        from blaze_tdf import Struct, Union, INT, STRING, STRUCT, UNION, encode_struct
        addr = Union(0, 'VALU', STRUCT, Struct(HOST=(STRING, local.encode()), IP=(INT, ip), PORT=(INT, BLAZE_PORT)))
        payload = encode_struct(Struct(ADDR=(UNION, addr), SECU=(INT, 0)))
        reply = (struct.pack('>HHHHB', len(payload), 5, 1, 0, 0x10) + msgnum.to_bytes(3, 'big') + payload)
        writer.write(reply)
        await writer.drain()
        print(f'{stamp()} redirector: Blaze at {local}:{BLAZE_PORT} secure=0 ({len(payload)} B)', flush=True)
    await close_writer(writer)
    return
    # (UFC 3 path below, kept for the plain HTTP redirector on 42230)
    data = await read_http_request(reader)
    head, _, body = data.partition(b'\r\n\r\n')
    print(f'{stamp()} redirector: {head.split(b"\r\n", 1)[0].decode("latin-1")} from {peer[0]}', flush=True)
    answer = server_instance_xml(local)
    writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/xml\r\nContent-Length: '
                 + str(len(answer)).encode() + b'\r\nConnection: close\r\n\r\n' + answer)
    await writer.drain()
    await close_writer(writer)
    print(f'{stamp()} redirector: Blaze at {local}:{BLAZE_PORT} (no TLS)', flush=True)


# Blaze components (core only: Ultimate Team, live events and the rest are not offered).
AUTHENTICATION, GAME_MANAGER, STATS, UTIL, MESSAGING, ASSOCIATION, GAME_REPORTING, USER_SESSIONS = (
    0x1, 0x4, 0x7, 0x9, 0xF, 0x19, 0x1C, 0x7802)
OFFERED = [AUTHENTICATION, GAME_MANAGER, STATS, UTIL, MESSAGING, ASSOCIATION, GAME_REPORTING, USER_SESSIONS]
FIFA14_AUTH = 0x23  # fifa14 PS4 sends its Blaze login (command 0xa) on this component, not 0x1
CLIENT_CONFIG = {
    'pingPeriod': '20s', 'connIdleTimeout': '120s', 'defaultRequestTimeout': '80s',
    'voipHeadsetUpdateRate': '1000', 'xlspConnectionIdleTimeout': '300',
    # fifa14 (from Impulsum14): make the game use token/Nucleus auto-login and skip the legal/Origin
    # prompts, so it logs in to our server without a real Origin account.
    'AUTH_TYPE': 'NUCLEUS', 'USE_TOKEN_AUTH': '1', 'ORIGIN_LOGIN_ENABLED': '1',
    'NUCLEUS_LOGIN_ENABLED': '1', 'SKIP_LEGAL_DOC': '1', 'ALLOW_OFFLINE': '1', 'AUTOLOGIN': '1',
    'OSDK_AUTH_REQUIRED': '1', 'OSDK_ONLINE_ENABLED': '1', 'OSDK_SERVER_VERSION': '3.15.08.0',
    'environment': 'prod', 'nucleusHost': '127.0.0.1', 'nucleusPort': '9988', 'useNucleusSSL': '0',
    # Nucleus OAuth endpoints (the client builds its login request with these; *.ea.com resolves here).
    'redirect_uri': 'http://127.0.0.1/success',
    'nucleusConnect': 'https://accounts.ea.com',
    'nucleusProxy': 'https://gateway.ea.com',
    'nucleusPortal': 'https://signin.ea.com',
    'consoleClientId': 'FIFA14_PS4_CLIENT',
    'projectId': '0',
    'pinServerEnv': 'prod',
    'pinEventFilterCommaDelimitList': '',
}


def fifa14_web_config(host_ip: str) -> dict:
    """fifa14 web-service URLs (Ultimate Team, DIME store/routing, EASW, POW, live content).

    Key set from Impulsum14's FIFA 14 server (UtilComponent.FetchClientConfigAsync). Without
    FUTBOOTCFGFILE_URL / ROUTINGCFGFILE_URL the client has no FUT boot config and Ultimate Team
    stalls on its spinner right after accountinfo. Host = this server; the port runtime maps the
    game's port 80 on the server address to 40080, so the URLs carry no port.
    """
    web = f'http://{host_ip}'
    live = f'{web}/fifa/fltOnlineAssets/C74DDF38-0B11-49b0-B199-2E2A11D1CC13/2014'
    cfg = {
        'OSDK_PEERBUFFERSIZE': '16384', 'OSDK_DISTBUFFERSIZE_IN': '16384', 'OSDK_DISTBUFFERSIZE_OUT': '16384',
        'OSDK_MAXGAMES': '16', 'OSDK_MAXROOMS': '16', 'OSDK_USERROOM_PREFIX': 'room',
        'OSDK_MATCHUP_TIMEOUT': '30', 'OSDK_KEEPALIVEINTERVAL': '30', 'OSDK_STATS_EMPTY_CELL': '-1',
        # JOIN_GAME_TIMEOUT (OSDK config+0x34): with '30' the invited copy's join operation ended
        # within ~100 ms and cancelled its Blaze join job before the game setup was handled ("This
        # game session is no longer available"); with '30000' the join completes
        'OSDK_TICKER_COUNT': '10', 'JOIN_GAME_TIMEOUT': '30000', 'OSDK_USERLIST_REQUEST_MAX_USERS': '50',
        'LIVE_CONTENT_HOST': f'{live}/', 'ROSTERUPDATE_URL': f'{live}/rosterupdate', 'ROSTER_URL': f'{live}/roster',
        'EASW/ENABLED': '1', 'OSDK_EASW_REQ_URL': f'{web}/easw/req', 'OSDK_EASW_AUTH_URL': f'{web}/easw/auth',
        'OSDK_EASW_EVENT_URL': f'{web}/easw/event', 'OSDK_EASW_MEDIA_URL': f'{web}/easw/media',
        'OSDK_EASW_GF_FILE_URL': f'{web}/easw/gf', 'OSDK_EASW_CONNECT_RETRY_PERIOD': '30',
        'OSDK_EASW_ALLOWED_LOCALES': 'en_US,en_GB,en_US.UTF-8,enUS,enGB,fr_FR,de_DE,es_ES,it_IT,pt_BR,nl_NL',
        'CMS_BASE_URL': f'{web}/cms', 'CMS_APIKEY': 'fifa14', 'CMS_SKUID': 'FFA14PS4',
        # The client appends 'ut/game/fifa14/...' straight to the RS4 base: it needs the trailing '/'.
        'FUT_URI': f'{web}/fut', 'FUT_RS4_BASE_URL': f'{web}/fut/rs4/',
        'FUTDYNAMICMESSAGES_URL_BASE': f'{web}/fut/dynamicmessages', 'FUTBOOTCFGFILE_URL': f'{web}/fut/',
        'ONLINE/SERVER_RS4': web, 'FIFA_RS4_URL': web, 'FIFA_RS4_TIMEOUT': '30',
        'FIFALEADERBOARD_BASE_URL': f'{web}/leaderboard',
        'ROUTINGCFGFILE_URL': f'{web}/dime/dimerouting.xml',
        'DIME_FILES_PATH': f'{web}/fifa/dime/gen4/', 'DIME_IMG_FILES_PATH': f'{web}/fifa/dime/gen4/',
        'DOWNLOADER_PATH': f'{web}/fifa/dl/gen4/',
        'CLIENT_TIMEOUT': '90', 'REQUEST_TIMEOUT': '80', 'EMAIL_OPT_IN': '0', 'PRIVATE_BETA': '0',
        'FIFA_POW_CONTENT_SERVER_URL': f'{web}/', 'FIFA_POW_MMM_URI': f'{web}/',
        'FIFA_POW_NUCLEUS_PROXY_URL': f'{web}/', 'FIFA_POW_URL': f'{web}/',
        'ONLINE/POW_CUSTOMCONTENTURL': host_ip, 'ONLINE/POW_CUSTOMURL': host_ip,
        'POW/ENABLE_ALL_UNLOCKABLES': '1', 'POW/POW_DISABLE_ERROR_BACKOUT': '1',
        'POW/SKIP_SCENARIO_ROSTER_DOWNLOAD': '1', 'POW/SEND_ACTIVITIES': '0', 'POW/ENABLE_USER_NEWS': '0',
        'FUT/ENABLED': '1', 'FUT/ALWAYS_SHOW_QUESTS_PANEL': '0', 'FUT/ALWAYS_SHOW_SMART_TUTORIALS': '0',
        'FUT/ALWAYS_SHOW_TUTORIALS': '0', 'FUT/DAY60_FIX_ENABLED': '0', 'FUT/FAKE_CARDS0_FAIL': '0',
        'FUT/HTTP_FRAME_DELAY': '0', 'FUT/LOG_RPUPS': '0', 'FUT/OVERRIDE_VERSION': '',
        'FUT/ROSTERUPDATE_URL': '', 'FUT/FUT_STAT_TUNING': '',
        'WEBOFFER_BASE_URI': '/', 'WEBOFFER_ENABLED': '0', 'WEBOFFER_HOST': host_ip, 'WEBOFFER_PORT': '80',
        'ABUSE_REPORTING_ENABLED': '0', 'SPONSORED_EVENT_ENABLED': '0',
        'EVENTS_URL': 'fifa/sponsoredevents/events_list.xml',
        'SPONSORED_EVENT_URL': 'fifa/sponsoredevents/events_list.xml',
        'ROSTER_UPDATE_ENABLED': '0', 'ROSTER_UPDATE_URL': 'fifa/fifalive/rosterupdate.xml',
        'BASE_URL': live, 'CONTENT_BASE_URL': live,
    }
    assets = f'{web}/onlineAssets/2014/fut/'
    for module in ('ACADEMY', 'AUCTIONS', 'BOOTSTRAP', 'CARDS', 'CLUB', 'DEFAULT', 'EVENTS', 'GAMEHUB',
                   'ITEMS', 'LEADERBOARDS', 'MAIN', 'PACKS', 'QUESTS', 'ROOT', 'RS4', 'SQUAD', 'STORE',
                   'TUTORIAL', 'WEBCONTENT', 'WEBSESSION'):
        cfg[f'FUT/MODULE_BASEURL_{module}'] = assets
        cfg[f'FUT/SINGLE_BASEURL_{module}'] = assets
    return cfg


def client_config_reply(request, host_ip: str = '127.0.0.1') -> bytes:
    """Util::fetchClientConfig: the same map for every config id (BlazeSDK, UfcConfig).

    The login keys of CLIENT_CONFIG win over the web map (they are the ones proven in game)."""
    config = fifa14_web_config(host_ip) | CLIENT_CONFIG
    return encode_struct([('CONF', MAP, (STRING, STRING, sorted(config.items())))])


QOS_PORT = 17502


def qos_config(host_ip: str):
    """QosConfigInfo (UFC reflection: BWPS, LNP, LTPS; QosPingSiteInfo: PSA, PSP).

    Matchmaking needs the client's QoS/network info (UserSessions updateNetworkInfo), which it
    only measures against the ping sites announced here. The sites are this server.
    """
    site = Struct(PSA=(STRING, host_ip), PSP=(INT, QOS_PORT))
    return Struct(BWPS=(STRUCT, site), LNP=(INT, 10), LTPS=(MAP, (STRING, STRUCT, [('local', site)])))


# fifa14 Blaze components the server advertises in preAuth (from Impulsum14's FIFA 14 server:
# Authentication, GameManager, Redirector?, Util, and the rest). Order does not matter.
FIFA14_COMPONENT_IDS = [1, 4, 5, 7, 9, 10, 11, 12, 13, 15, 21, 25, 28, 2049, 2050, 30722]


def preauth_reply(request, host_ip: str = '127.0.0.1') -> bytes:
    return encode_struct([
        ('ANON', INT, 0),
        ('ASRC', STRING, '303107'),
        ('CIDS', LIST, (INT, FIFA14_COMPONENT_IDS)),
        ('CNGN', STRING, ''),
        ('CONF', STRUCT, Struct(CONF=(MAP, (STRING, STRING, sorted(CLIENT_CONFIG.items()))))),
        ('ESRC', STRING, '303107'),
        ('INST', STRING, 'fifa-2014-ps4'),
        ('MINR', STRING, '0'),
        ('NASP', STRING, 'cem_ea_id'),
        ('PILD', STRING, ''),
        ('PLAT', STRING, 'ps4'),
        ('PTAG', STRING, ''),
        ('QOSS', STRUCT, qos_config(host_ip)),
        ('RSRC', STRING, '303107'),
        ('SVER', STRING, 'FIFA14 Blaze 13.3.0.5.0'),
    ])


CENSUS = 0xA
NOTIFICATIONS = 0x84F  # UFCNotifications, GetUFCNotifications is command 1
H2H_SEASONS = 0x815  # H2HSeasonsComponent; getH2HSeasonInfo is command 3 (the eboot's component table)


def h2h_season_info(request) -> bytes:
    """H2HSeasons getH2HSeasonInfo -> H2HSeasonInfo (UFC reflection).

    Online head-to-head (Quick Fight's ufcH2HUnranked) reads the season config: divisions with
    their max rounds, the player's division and stats. An empty reply leaves no divisions, and the
    online fight lobby never fills in. Ten divisions, a season running for a year, no history.
    """
    import time
    divisions = [Struct(MXRD=(INT, 5 if n == 1 else 3), NAME=(STRING, f'Division {n}'),
                        PTTS=(INT, (10 - n) * 100)) for n in range(1, 11)]
    config = Struct(BTDV=(INT, 10), DFMR=(INT, 3), DVCC=(LIST, (STRUCT, divisions)), NPDM=(INT, 0),
                    OHVT=(INT, 10), PLDV=(INT, 10), TCMR=(INT, 5), TCPT=(INT, 3), UFGS=(INT, 0))
    stats = Struct(CSET=(INT, int(time.time()) + 365 * 86400), CSID=(INT, 1), CURD=(INT, 10),
                   LOSS=(INT, 0), PNTS=(INT, 0), TCS=(STRUCT, Struct(ISCP=(INT, 0), TCP=(INT, 0))),
                   WINS=(INT, 0))
    featured = Struct(FFFL=(LIST, (STRUCT, [])), PPF=(INT, 0), TMST=(INT, 0))
    return encode_struct(Struct(CLCF=(STRUCT, config), FFIN=(STRUCT, featured),
                                GHRL=(LIST, (STRUCT, [])), STAT=(STRUCT, stats)))


def census_subscribe(request) -> bytes:
    """CensusData command 5 replies with SubscribeToCensusDataUpdatesResponse.

    The three periods are TimeValues. This eboot visits them as plain integers
    (wire type 0) holding microseconds. Type 0xB, type 0xE, and the census list
    were rejected or expired immediately. 60s here is 60_000_000, not 60.
    """
    return encode_struct([
        ('CNP', INT, 15_000_000),   # censusNotificationPeriod, 15s
        ('NTMT', INT, 60_000_000),  # notificationTimeout, 60s
        ('RTMT', INT, 60_000_000),  # resubscribeTimeout, 60s
    ])


def ufc_notifications(request) -> bytes:
    """FighterNet reads GetUFCNotifications. An empty reply is the unavailable screen.

    One accolade card titled Dummy is enough to show the feed is alive.
    """
    card = [
        ('LCCI', STRING, 'Dummy is online'),       # localizedContentInfo
        ('LTLI', STRING, 'Dummy'),                 # localizedTitleInfo
        ('NCID', INT, 1),                          # contentId
        ('NCTY', INT, 1),                          # contentType, accolades
    ]
    return encode_struct([
        ('FTVS', LIST, (STRUCT, [card])),          # uFCNotificationList
    ])


def ping_reply(request) -> bytes:
    """Util::ping (command 2): the server's current time; the client pings to keep the session."""
    return encode_struct([('STIM', INT, int(datetime.datetime.now().timestamp()))])


# fifa14 Authentication commands (from Impulsum14): make the game skip legal docs / Origin
# account and consider itself signed in.
AUTH_LOGOUT, AUTH_GETTOSINFO, AUTH_GETLEGALDOCSINFO = 0x46, 0x2A, 0xF2


def legal_docs_info(request) -> bytes:
    """getLegalDocsInfo (242): nothing pending, so the game does not show a legal prompt."""
    return encode_struct([('EAMC', INT, 1), ('LHST', STRING, ''), ('PMC', INT, 1),
                          ('PPUI', STRING, ''), ('TSUI', STRING, '')])


def tos_info(request) -> bytes:
    """getTosInfo (42): empty/zero fields (no terms to accept)."""
    return encode_struct([('EAMC', INT, 1), ('PMC', INT, 1)])


# fifa14 online services the game polls right after login. Empty replies made it retry forever and
# never reach the online modes; these give the valid (minimal) responses it waits for.
ENTITLEMENT_GROUPS = ('FIFA14PS4BoxContent', 'FIFA14PS3')  # the groups the game asks about
AUTH_LISTENTITLEMENTS = 0x20
MESSAGING_FETCHMESSAGES = 0x2
USERSESSIONS_LOOKUPUSERS = 0xD


def _entitlement(group: str, pid: int, ent_id: int, tag: str = '') -> 'Struct':
    """One ACTIVE, ONLINE_ACCESS entitlement (Impulsum14 Blaze::Authentication::Entitlement):
    the account owns FIFA 14's online play for this group."""
    return Struct(DEVI=(STRING, ''), GDAY=(STRING, '2013-09-24T00:00:00Z'), GNAM=(STRING, group),
                  ID=(INT, ent_id), ISCO=(INT, 0), PID=(INT, pid), PJID=(STRING, ''),
                  PRCA=(INT, 1), PRID=(STRING, group), STAT=(INT, 1), STRC=(INT, 1),
                  TAG=(STRING, tag or group), TDAY=(STRING, ''), TYPE=(INT, 1), UCNT=(INT, 0), VER=(INT, 0))


def entitlements_reply(request) -> bytes:
    """Authentication::listEntitlements (32) -> Entitlements{NLST}: grant online access for every
    group name the game asks about, so the online modes do not block as 'not entitled'."""
    pid = request['BUID'][1] if request and request.get('BUID', (0, 0))[0] == INT else 0
    groups = list(ENTITLEMENT_GROUPS)
    if request and request.get('GNLS', (0, None))[0] == LIST and request['GNLS'][1][1]:
        groups = request['GNLS'][1][1]
    items = [_entitlement(g, pid, 1000000001 + i) for i, g in enumerate(groups)]
    # fifa14 counts entitlements by TAG == 'ONLINE_ACCESS' (the EA online pass, fn 0x8800c0 in the
    # base eboot) before Pro Clubs / Ultimate Team open; the group-named tags alone count zero.
    items += [_entitlement(g, pid, 1000000101 + i, 'ONLINE_ACCESS') for i, g in enumerate(groups)]
    return encode_struct([('NLST', LIST, (STRUCT, items))])


def fetch_messages_reply(request) -> bytes:
    """Messaging::fetchMessages (2) -> FetchMessageResponse{MCNT}: an empty inbox (count 0)."""
    return encode_struct([('MCNT', INT, 0)])


USER_SETTINGS = {}   # (user id, key) -> data: Util userSettingsSave / userSettingsLoad (in memory)


def _setting_key(request):
    key = request.get('KEY', (STRING, '')) if request else (STRING, '')
    uid = request.get('UID', (INT, 0)) if request else (INT, 0)
    return (uid[1] if uid[0] == INT else 0, key[1] if key[0] == STRING else '')


def user_settings_load(request) -> bytes:
    """Util::userSettingsLoad (10) -> UserSettingsResponse{DATA, KEY}: what was saved under KEY
    (empty when nothing was). An empty reply made fifa14 re-save and re-load every few seconds."""
    uid, key = _setting_key(request)
    return encode_struct([('DATA', STRING, USER_SETTINGS.get((uid, key), '')), ('KEY', STRING, key)])


def user_settings_save(request) -> bytes:
    """Util::userSettingsSave (11): keep DATA under KEY for later loads."""
    uid, key = _setting_key(request)
    data = request.get('DATA', (STRING, '')) if request else (STRING, '')
    USER_SETTINGS[(uid, key)] = data[1] if data[0] == STRING else ''
    return b''


STATS_GET_STAT_GROUP, STATS_GET_STATS_BY_GROUP_ASYNC, STATS_GET_STATS_ASYNC_NOTIFICATION = 4, 0x10, 50
STATS_GET_LEADERBOARD_TREE_ASYNC, STATS_GET_LEADERBOARD_TREE_NOTIFICATION = 0x11, 51


def leaderboard_tree_notification(request) -> bytes:
    """Stats GetLeaderboardTreeNotification (51) = LeaderboardTreeNode{CHDE CHDS LAST NAME NDID RTNM
    SDES}: the answer to getLeaderboardTreeAsync (17), one notification per node. fifa14's 'Friends
    Leaderboards' screen (Amistosos Online, triangle) waits for it forever without it, and while it
    waits the game ignores invitations. Only the folder itself, no boards (LAST=1, no children)."""
    name = _string_field(request, 'NAME')
    return encode_struct([('CHDE', INT, 0), ('CHDS', INT, 0), ('LAST', INT, 1), ('NAME', STRING, name),
                          ('NDID', INT, 1), ('RTNM', STRING, name), ('SDES', STRING, name)])


def _string_field(request, tag):
    value = request.get(tag, (STRING, '')) if request else (STRING, '')
    return value[1] if value[0] == STRING else ''


# KSUM value -2: the caller gives the scope's value. The client's StatsAPI (0x1cd4920) counts the
# group's -2 scopes and fails a view with STATS_ERR_BAD_SCOPE_INFO (0x100007) unless the view gives
# exactly that many, each within the scope's KSVL ranges (getKeyScopesMap).
GROUP_KEY_SCOPES = {'MyFriends': [('friend', -2)]}
STATS_GET_KEY_SCOPES_MAP = 0xf


def key_scopes_reply(request) -> bytes:
    """Stats::getKeyScopesMap (15) -> KeyScopes{KSIT: {name: KeyScopeItem{AGKY ENAG KSVL}}}.
    fifa14 asks it at login; the stats views it builds later accept only the key scopes named
    here ('friend': a friend's id, head-to-head records of the friendlies). KSVL: the valid
    value ranges (start -> end), any id."""
    item = Struct(AGKY=(INT, 0), ENAG=(INT, 0), KSVL=(MAP, (INT, INT, [(0, (1 << 63) - 1)])))
    return encode_struct([('KSIT', MAP, (STRING, STRUCT, [(name, item) for name in KEY_SCOPES]))])


KEY_SCOPES = sorted({scope for scopes in GROUP_KEY_SCOPES.values() for scope, _ in scopes})


def stat_group_reply(request) -> bytes:
    """Stats::getStatGroup (4) -> StatGroupResponse{CNAM DESC ETYP KSUM META NAME STAT} (Blaze3SDK).
    fifa14 asks 'VProStatAccom' while loading Pro Clubs info; an empty reply left the following
    getStatsByGroupAsync without a group name. No stat columns: every stat reads as its default."""
    name = _string_field(request, 'NAME')
    # KSUM: the group's key scopes. fifa14's 'MyFriends' download (head-to-head record with one
    # friend, FE DownloadStats with key scope 'friend' = the friend's id) fails at once
    # (FE::FIFA::StatsDownloadFail 'MyFriends' -> popup 63 in the friendly lobby) when the group
    # has no such key scope.
    scopes = GROUP_KEY_SCOPES.get(name, [])
    return encode_struct([('CNAM', STRING, ''), ('DESC', STRING, name), ('ETYP', OBJTYPE, (USER_SESSIONS, 1)),
                          ('KSUM', MAP, (STRING, INT, scopes)), ('META', STRING, ''), ('NAME', STRING, name),
                          ('STAT', LIST, (STRUCT, []))])


def stats_async_notification(request) -> bytes:
    """Stats GetStatsAsyncNotification (50) = KeyScopedStatValues{GRNM KEY LAST STS VID}: the result
    of getStatsByGroupAsync, which itself replies empty. LAST=1 + no entities = 'no stats yet'.
    Without it the game waits forever ('Carregando informacoes do Pro Clubs...')."""
    vid = request.get('VID', (INT, 0)) if request else (INT, 0)
    # StatValues.STAT = [EntityStats{EID ETYP POFF STAT[string]}]: one row per asked entity, no
    # columns (every stat at its default). fifa14's head-to-head loader (FE 'MyFriends' download,
    # loader 0x26 in the friendly lobby) reports FE::FIFA::StatsDownloadFail -> popup 63 when the
    # answer has no row for the player it asked about.
    eids = request.get('EID', (LIST, (INT, [])))[1][1] if request else []
    rows = [Struct(EID=(INT, eid), ETYP=(OBJTYPE, (USER_SESSIONS, 1)), POFF=(INT, 0), STAT=(LIST, (STRING, [])))
            for eid in eids]
    stats = Struct(AGGR=(LIST, (STRUCT, [])), STAT=(LIST, (STRUCT, rows)))
    return encode_struct([('GRNM', STRING, _string_field(request, 'NAME')), ('KEY', STRING, ''),
                          ('LAST', INT, 1), ('STS', STRUCT, stats), ('VID', INT, vid[1] if vid[0] == INT else 0)])


def lookup_users_reply(request) -> bytes:
    """UserSessions::lookupUsers (13) -> UserDataResponse{ULST: [UserData{EDAT, FLGS, USER}]}.

    fifa14 looks its friends up by persona name (LTYP 1; the PSN friend list names them): each
    one this server knows comes back with its ids, ONLINE|SUBSCRIBED when connected. Ids (ID,
    AID, EXID) match too. Unknown users are left out, as a real server does."""
    wanted = (request or {}).get('ULST', (LIST, (STRUCT, [])))[1][1]
    found = []
    for item in wanted:
        name = (item.get('NAME', (STRING, ''))[1] or '').lower()
        ids = {item.get(tag, (INT, 0))[1] for tag in ('ID', 'AID', 'PIDI', 'ORIG')} - {0}
        external = item.get('EXID', (INT, 0))[1]
        for account in IDENTITIES.accounts.values():
            if ((name and account.name.lower() == name) or account.id in ids
                    or (external and account.psn_id == external)):
                if account not in found:
                    found.append(account)
                break
    users = []
    for account in found:
        user = Struct(AID=(INT, account.id), ALOC=(INT, 1701729619), EXBB=(BLOB, b''),
                      EXID=(INT, account.psn_id), ID=(INT, account.id), NAME=(STRING, account.name),
                      ORIG=(INT, account.id), PIDI=(INT, account.id))
        extended = Struct(ADDR=(UNION, Union()),
                          QDAT=(STRUCT, Struct(DBPS=(INT, 0), NATT=(INT, 0), UBPS=(INT, 0))))
        flags = 3 if account.id in ONLINE else 0  # SUBSCRIBED | ONLINE
        users.append(Struct(EDAT=(STRUCT, extended), FLGS=(INT, flags), USER=(STRUCT, user)))
    print(f'{stamp()} lookupUsers {[i.get("NAME", (0, ""))[1] for i in wanted]} -> '
          f'{[(a.name, a.id, a.id in ONLINE) for a in found]}', flush=True)
    return encode_struct([('ULST', LIST, (STRUCT, users))])


HANDLERS = {
    (UTIL, 0x7): preauth_reply,
    (UTIL, 0x1): client_config_reply,
    (UTIL, 0x2): ping_reply,
    (STATS, STATS_GET_STAT_GROUP): stat_group_reply,
    (STATS, STATS_GET_KEY_SCOPES_MAP): key_scopes_reply,
    (STATS, STATS_GET_STATS_BY_GROUP_ASYNC): lambda request: b'',
    (UTIL, 0xa): user_settings_load,
    (UTIL, 0xb): user_settings_save,
    (AUTHENTICATION, AUTH_LOGOUT): lambda request: b'',
    (AUTHENTICATION, AUTH_GETTOSINFO): tos_info,
    (AUTHENTICATION, AUTH_GETLEGALDOCSINFO): legal_docs_info,
    (AUTHENTICATION, AUTH_LISTENTITLEMENTS): entitlements_reply,
    (MESSAGING, MESSAGING_FETCHMESSAGES): fetch_messages_reply,
    (USER_SESSIONS, USERSESSIONS_LOOKUPUSERS): lookup_users_reply,
    (UTIL, 0x5): lambda request: encode_struct(telemetry_config()),
    (CENSUS, 0x5): census_subscribe,
    (NOTIFICATIONS, 0x1): ufc_notifications,
    (H2H_SEASONS, 0x3): h2h_season_info,
}


# AssociationLists commands in the client's table, in the order of the command
# names: 4 getListForUser, 5 getLists, 10 subscribeToLists.
FRIEND_COMMANDS = {4, 5, 10}


def friend_lists(viewer) -> bytes:
    """One friend list containing every other player connected to this server."""
    others = [account.id for account in ONLINE.values() if account.id != viewer.id]
    info = [
        ('ALST', STRUCT, [          # list identification
            ('LNM', STRING, 'friend'),
            ('TYPE', INT, 1),
        ]),
        ('BIDS', LIST, (INT, others)),
    ]
    return encode_struct([
        ('LSDT', LIST, (STRUCT, [info])),  # listsInfo
    ])


# fifa14 (Blaze3 AssociationLists, schemas from Impulsum14's SDK): 6 getLists(GetListsRequest
# ALST/MXRC/OFRC) -> Lists{LMAP: [ListMembers{INFO ListInfo, MEML [ListMemberInfo], OFRC, TOCT}]}.
FIFA14_GET_LISTS = 6


def fnv1a64(text: str) -> int:
    """The runtime's PSN account id of a player name (runtime_net.c account_id)."""
    h = 1469598103934665603
    for b in text.encode():
        h = ((h ^ b) * 1099511628211) & 0xffffffffffffffff
    return h
EXTERNAL_PSN = 2  # Blaze3 ExternalSystemId PS3 = the PSN


def fifa14_get_lists(request, viewer) -> bytes:
    """The lists fifa14 asks for at login: its friend list (TYPE 1) holds every other player online
    here, keyed by the PSN account id (XREF) that its PSN friend list (runtime) names; the
    OSDK preferred/avoid lists stay empty."""
    import time
    asked = (request or {}).get('ALST', (LIST, (STRUCT, [])))[1][1]
    now = int(time.time())
    lists = []
    for info in asked:
        ident = info.get('LID', (STRUCT, Struct()))[1]
        list_type = ident.get('TYPE', (INT, 0))[1]
        members = []
        if list_type == 1:
            # every player this server knows (the copies on this PC are known from the start), so a
            # copy that logs in first still lists the one that logs in later
            for account in sorted(IDENTITIES.accounts.values(), key=lambda a: a.id):
                if account.id == viewer.id:
                    continue
                member_id = Struct(BLID=(INT, account.id), PNAM=(STRING, account.name),
                                   XREF=(INT, account.psn_id), XTYP=(INT, EXTERNAL_PSN))
                members.append(Struct(LMID=(STRUCT, member_id), TIME=(INT, now)))
        lists.append(Struct(INFO=(STRUCT, info), MEML=(LIST, (STRUCT, members)),
                            OFRC=(INT, 0), TOCT=(INT, len(members))))
        if list_type == 1:
            print(f'{stamp()} friends: {viewer.name} getLists friend list -> '
                  f'{[m["LMID"][1]["PNAM"][1] for m in members]}', flush=True)
    return encode_struct(Struct(LMAP=(LIST, (STRUCT, lists))))


async def blaze(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    peer = writer.get_extra_info('peername')
    print(f'{stamp()} blaze: client {peer[0]}:{peer[1]}', flush=True)
    buffer = bytearray()
    session = None
    games = ufc3_games  # GameManager module of this client (fifa14_games after a fifa14 login)
    online_id = None
    notes = []
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            buffer += data
            for frame in read_frames(buffer):
                if frame.msg_type == PING:
                    writer.write(Frame(frame.component, frame.command, frame.msg_num, PING_REPLY).encode())
                    continue
                decoded = True
                try:
                    request, consumed = decode_struct(frame.payload)
                    if consumed != len(frame.payload):
                        raise ValueError('trailing or truncated TDF data')
                    logged = Struct({tag: (kind, '<redacted>' if tag in ('AUTH', 'KEY') else value)
                                     for tag, (kind, value) in request.items()})
                    text = dump(logged)
                except Exception as error:  # keep serving; the raw bytes are saved
                    decoded = False
                    request, _ = decode_partial(frame.payload)
                    raw = os.path.join(RAW_DIR, f'{frame.component:x}-{frame.command:x}-{frame.msg_num}.bin')
                    os.makedirs(RAW_DIR, exist_ok=True)
                    with open(raw, 'wb') as f:
                        f.write(frame.payload)
                    text = (f'(partly decoded: {error}; raw payload in {raw})\n' + dump(request))
                handler = HANDLERS.get((frame.component, frame.command))
                known = handler or frame.component == ufc3_games.GAME_MANAGER or (frame.component, frame.command) in ((AUTHENTICATION, 0xa), (FIFA14_AUTH, 0xa), (UTIL, 8))
                print(f'{stamp()} blaze: {frame}{"" if known else "  (no handler: empty reply)"}', flush=True)
                if text:
                    print('  ' + text.replace('\n', '\n  '), flush=True)
                if not session and frame.component not in (UTIL, AUTHENTICATION, FIFA14_AUTH):
                    # A client that reconnected after a server restart resumes without logging in.
                    # Close it: the game then reports the lost connection and logs in again,
                    # instead of waiting forever on requests this server cannot attribute.
                    print(f'{stamp()} blaze: request before login from {peer[0]}; closing so the game '
                          f'logs in again', flush=True)
                    return
                if (frame.component, frame.command) in ((AUTHENTICATION, 0xa), (FIFA14_AUTH, 0xa)):
                    try:
                        account, key, payload = IDENTITIES.login(request)
                    except ValueError as error:
                        # Never grant a session on a bogus/replayed code. Close until
                        # Fire2's error metadata contract is implemented and verified.
                        print(f'{stamp()} blaze: login rejected ({error})', flush=True)
                        return
                    session = (account, key)
                    # fifa14 logs in on its own component (0x23) and speaks Blaze3 GameManager
                    games = fifa14_games if frame.component == FIFA14_AUTH else ufc3_games
                    previous = CONNECTIONS.get(account.id)
                    if previous is not None and previous is not writer:
                        send_game_notes(ufc3_games.leave(account.id, game_log, writer=previous))
                        previous.close()
                    CONNECTIONS[account.id] = writer
                    ONLINE[account.id] = account
                    online_id = account.id
                    print(f'{stamp()} blaze: authenticated account {account.id} ({account.name}), '
                          f'{len(ONLINE)} online', flush=True)
                elif (frame.component, frame.command) == (UTIL, 8):
                    if not session:
                        print(f'{stamp()} blaze: postAuth before login rejected', flush=True)
                        return
                    payload = post_auth(session[0])
                elif frame.component == ASSOCIATION and frame.command == FIFA14_GET_LISTS and session:
                    payload = fifa14_get_lists(request, session[0])
                elif frame.component == ASSOCIATION and frame.command in FRIEND_COMMANDS and session:
                    payload = friend_lists(session[0])
                    print(f'{stamp()} friends: {session[0].name} sees '
                          f'{len(ONLINE) - 1} other player(s)', flush=True)
                elif (frame.component, frame.command) == (UTIL, 0x7):
                    payload = preauth_reply(request, advertised(writer.get_extra_info('sockname')[0]))
                elif (frame.component, frame.command) == (UTIL, 0x1):
                    payload = client_config_reply(request, advertised(writer.get_extra_info('sockname')[0]))
                elif frame.component == ufc3_games.GAME_MANAGER and session:
                    try:
                        if CONNECTIONS.get(session[0].id) is not writer:
                            raise ufc3_games.GameError('request from an obsolete connection')
                        if not decoded:
                            raise ufc3_games.GameError('GameManager requires a fully decoded request')
                        result = games.handle(frame.command, request, session[0], writer, peer[0], game_log)
                        if result is None:
                            # Explicitly accepted telemetry. No metrics consumer yet.
                            if frame.command != 0xAB:
                                raise ufc3_games.GameError('unsupported GameManager command',
                                                          ufc3_games.ERR_COMMAND_NOT_FOUND)
                            result = (b'', [])
                        payload, notes = result
                    except (ValueError, TypeError, IndexError, KeyError) as error:
                        code = getattr(error, 'code', ufc3_games.ERR_SYSTEM)
                        writer.write(Frame(frame.component, frame.command, frame.msg_num, ERROR_REPLY,
                                           metadata=encode_struct(Struct(ERRC=(INT, code)))).encode())
                        game_log(f'rejected command {frame.command:#x} for {session[0].name}: {error}')
                        continue
                else:
                    payload = handler(request) if handler else b''
                writer.write(Frame(frame.component, frame.command, frame.msg_num, REPLY, payload).encode())
                if (frame.component, frame.command) == (STATS, STATS_GET_STATS_BY_GROUP_ASYNC):
                    writer.write(Frame(STATS, STATS_GET_STATS_ASYNC_NOTIFICATION, 0, NOTIFICATION,
                                       stats_async_notification(request)).encode())
                if (frame.component, frame.command) == (STATS, STATS_GET_LEADERBOARD_TREE_ASYNC):
                    writer.write(Frame(STATS, STATS_GET_LEADERBOARD_TREE_NOTIFICATION, 0, NOTIFICATION,
                                       leaderboard_tree_notification(request)).encode())
                send_game_notes(notes)
                notes = []
                if (frame.component, frame.command) in ((AUTHENTICATION, 0xa), (FIFA14_AUTH, 0xa)):
                    writer.write(Frame(USER_SESSIONS, 8, 0, NOTIFICATION,
                                       user_authenticated(*session)).encode())
                    writer.write(Frame(USER_SESSIONS, 2, 0, NOTIFICATION, user_added(session[0])).encode())
                    writer.write(Frame(USER_SESSIONS, 5, 0, NOTIFICATION, user_updated(session[0])).encode())
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        if online_id is not None:
            if CONNECTIONS.get(online_id) is writer:
                CONNECTIONS.pop(online_id, None)
                ONLINE.pop(online_id, None)
            send_game_notes(ufc3_games.leave(online_id, game_log, writer=writer))
            send_game_notes(fifa14_games.leave(online_id, game_log, writer=writer))
        await close_writer(writer)
    print(f'{stamp()} blaze: client {peer[0]}:{peer[1]} left', flush=True)
    writer.close()


def send_game_notes(notes):
    for target, note in notes:
        if not ufc3_games.live(target):
            continue
        try:
            target.write(note.encode())
        except ConnectionError:
            target.close()
        else:
            print(f'{stamp()} game: -> {note}', flush=True)


async def game_maintenance():
    while True:
        await asyncio.sleep(1)
        send_game_notes(ufc3_games.expire(game_log))
        send_game_notes(fifa14_games.expire(game_log))


def game_log(text):
    print(f'{stamp()} game: {text}', flush=True)


def easo_login_answer(headers) -> bytes:
    """SportsLoginService::Login reads these response headers and rejects an empty one."""
    name = headers.get('X-UFC3-Online-Id', 'Player').replace('\r', '').replace('\n', '') or 'Player'
    try:
        user_id = int(headers.get('X-UFC3-Psn-Id', '1000000001'))
    except ValueError:
        user_id = 1000000001
    fields = {
        'EASW-Token': 'local-token',
        'EASW-Token-Version': '1',
        'EASW-Token-Expiry-Time': '1999999999',
        'EASW-Nucleus-Persona': str(user_id),
        'EASW-Nucleus-User': str(user_id),
        'EASW-Nucleus-Display-Name': name,
        'EASW-Userid': str(user_id),
        'EASW-Session': 'local-session',
    }
    head = ''.join(f'{key}: {value}\r\n' for key, value in fields.items())
    return (f'HTTP/1.1 200 OK\r\n{head}Content-Length: 0\r\nConnection: close\r\n\r\n').encode()


def json_answer(status, body):
    import json
    encoded = json.dumps(body).encode()
    return (f'HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {len(encoded)}\r\n'
            'Connection: close\r\n\r\n').encode() + encoded


_FUT_STATE = {'module': None, 'mtime': 0.0}


def fut_module():
    """tools/fifa14_fut.py, reloaded when the file changes: FUT answers can be edited while the game
    and this server keep running (each FUT test used to cost a full game boot)."""
    import importlib
    module = _FUT_STATE['module']
    if module is None:
        import fifa14_fut as module
        _FUT_STATE['module'] = module
    try:
        mtime = os.path.getmtime(module.__file__)
    except OSError:
        return module
    if _FUT_STATE['mtime'] and mtime != _FUT_STATE['mtime']:
        try:
            module = importlib.reload(module)
            _FUT_STATE['module'] = module
            print(f'{stamp()} fut: fifa14_fut.py reloaded', flush=True)
        except Exception as error:  # noqa: BLE001 - keep serving the old version on a broken edit
            print(f'{stamp()} fut: reload failed ({error}); keeping the previous version', flush=True)
    _FUT_STATE['mtime'] = mtime
    return module


FIFA14_WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fifa14-online', 'web')
FIFA14_STATIC = {'dimerouting.xml': 'dimerouting.xml', 'cfgrouting.xml': 'dimerouting.xml',
                 'futboot.xml': 'futBoot.xml', 'dimecfg.xml': 'dimecfg.xml', 'storecfg.xml': 'storecfg.xml'}


def fifa14_static_file(path: str):
    """(file name, bytes) for a fifa14 config file request, else None."""
    lp = path.lower()
    name = next((FIFA14_STATIC[k] for k in FIFA14_STATIC if lp.endswith(k)), None)
    if name is None and lp.rstrip('/').endswith('/fut') and path.endswith('/'):
        name = 'futBoot.xml'   # FUTBOOTCFGFILE_URL is a folder; the client may fetch it bare
    if name is None and 'storedesc' in lp and lp.endswith('.xml'):
        name = 'storedesc.xml'
    if name is None:
        return None
    try:
        with open(os.path.join(FIFA14_WEB_DIR, name), 'rb') as f:
            return name, f.read()
    except OSError:
        return None


def fut_response(body, status):
    """An Ultimate Team HTTP reply with the FUT session headers the client expects on every call."""
    import json
    fifa14_fut = fut_module()
    raw = body if isinstance(body, bytes) else (body.encode() if isinstance(body, str) else json.dumps(body).encode())
    pid = str(fifa14_fut.current())
    sid = fifa14_fut.sid_for(fifa14_fut.current())
    # The full EASW/FUT session header set the SportsLogin/FUT client validates (a missing one leaves
    # the FUT session unestablished and the client spins forever). Mirror easo_login_answer.
    headers = {'Content-Type': 'application/json; charset=utf-8', 'X-UT-SID': sid, 'X-POW-SID': sid,
               'sid': sid, 'EASW-Session': 'local-session', 'EASW-Token': 'local-token',
               'EASW-Token-Version': '1', 'EASW-Token-Expiry-Time': '1999999999',
               'EASW-Nucleus-Persona': pid, 'EASW-Nucleus-User': pid,
               'EASW-Nucleus-Display-Name': fifa14_fut.current_name(), 'EASW-Userid': pid}
    head = ''.join(f'{key}: {value}\r\n' for key, value in headers.items())
    return (f'HTTP/1.1 {status}\r\n{head}Content-Length: {len(raw)}\r\n'
            'Connection: close\r\n\r\n').encode() + raw


def nucleus_answer(request: bytes, local_ip: str = '', peer_ip: str = '') -> bytes:
    import urllib.parse
    from email.parser import BytesHeaderParser
    head, _, body = request.partition(b'\r\n\r\n')
    line, _, raw_headers = head.partition(b'\r\n')
    headers = BytesHeaderParser().parsebytes(raw_headers + b'\r\n\r\n')
    request_line = line.decode('latin-1').split(' ')
    method = request_line[0] if request_line else 'GET'
    target = request_line[1] if len(request_line) >= 2 else '/'
    if target.startswith('//'):
        # fifa14 builds '//pow/auth' (base URL '/' + '/pow/...'); urlsplit would read 'pow' as a host.
        target = '/' + target.lstrip('/')
    url = urllib.parse.urlsplit(target)
    query = dict(urllib.parse.parse_qsl(url.query))
    form = dict(urllib.parse.parse_qsl(body.decode('utf-8')))
    try:
        # fifa14 does not send the runtime's X-UFC3-Psn-Id header the way UFC 3 does; fall back to a
        # fixed local account so the Nucleus OAuth grants a code (one local player per machine).
        psn_id = int(headers.get('X-UFC3-Psn-Id') or 0)
        identified = bool(psn_id)
        if not psn_id:
            # fifa14 has no X-UFC3 header, but its requests carry the runtime's PSN authorization
            # code "UFC3NATIVE-<account id>" (a hash of BB_USER_NAME): one account per game copy,
            # so two copies on one PC are two players.
            import re
            found = re.search(rb'UFC3NATIVE-([0-9a-f]{16})', request)
            psn_id = int(found.group(1), 16) if found else DEFAULT_PSN_ID
            identified = bool(found)
            if found and url.path == '/connect/auth':
                print(f'{stamp()} nucleus: PSN code -> account key {psn_id:#x}', flush=True)
        # Token calls that do not identify the player are checked by the code/token alone.
        check_psn = psn_id if identified else None
        if url.path == '/getPeerAddress':
            # fifa14 ProtoMangle demangler (demangler.ea.com TCP 3658): plaintext key=value lines
            import ipaddress
            print(f'{stamp()} demangler: GET {url.path}?{url.query} from {peer_ip} on {local_ip}', flush=True)
            try:
                my_ip = int(ipaddress.ip_address(query.get('myIP', peer_ip or '0.0.0.0')))
            except ValueError:
                my_ip = int(ipaddress.ip_address(peer_ip or '0.0.0.0'))
            found = fifa14_games.demangle(my_ip, int(query.get('myPort', '0') or 0), game_log)
            if found:
                ip, port = found
                text = f'status=success\r\npeerIP={ipaddress.ip_address(ip)}\r\npeerPort={port}\r\n'
            else:
                text = 'status=probe\r\n'
            body_bytes = text.encode()
            return (f'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: {len(body_bytes)}\r\n'
                    'Connection: close\r\n\r\n').encode() + body_bytes
        if url.path == '/connect/auth':
            client_id = query.get('client_id', '')
            account = None
            # One game copy = one (client address, server address) pair: two copies on one PC reach
            # the server on 127.0.0.1 / 127.0.0.2, two PCs come from different addresses.
            where = (peer_ip, local_ip)
            fixed_id = None
            if local_ip.startswith('127.') and local_ip.split('.')[-1].isdigit():
                # copy <n> on this PC (BB_FIFA_INSTANCE) is always account 10000000<n>
                fixed_id = 1000000000 + int(local_ip.split('.')[-1])
            if not identified:
                # fifa14's later codes (Blaze, FOS) come without the PSN code: the copy that asked
                # from this address before is the same player.
                bearer = (headers.get('Authorization') or '').split()[-1:] or ['']
                for tok in (query.get('access_token', ''), bearer[0]):
                    if tok:
                        try:
                            account, _ = IDENTITIES.token_account(tok, None)
                            break
                        except ValueError:
                            pass
                account = account or ADDRESS_ACCOUNTS.get(where)
                print(f'{stamp()} nucleus: /connect/auth unidentified on {local_ip} from {peer_ip} -> '
                      f'{"account %d" % account.id if account else "new account for this address"}', flush=True)
                if account is None and fixed_id and fixed_id != DEFAULT_PSN_ID:
                    import ipaddress
                    psn_id = int(ipaddress.ip_address(local_ip))
            account = account or IDENTITIES.account(psn_id, headers.get('X-UFC3-Online-Id', 'Player'), fixed_id)
            ADDRESS_ACCOUNTS[where] = account
            code = IDENTITIES.issue_code(account, client_id)
            redirect = query.get('redirect_uri', 'http://127.0.0.1/success')
            # The client consumes this Location; it does not fetch an external URI.
            if '\r' in redirect or '\n' in redirect:
                raise ValueError('invalid redirect URI')
            location = redirect + ('&' if '?' in redirect else '?') + 'code=' + code
            print(f'{stamp()} nucleus: issued code for {client_id}, account {account.id}', flush=True)
            return (f'HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\n'
                    'Connection: close\r\n\r\n').encode()
        if url.path == '/connect/token':
            # UFC sends POST with the grant in the URL and an empty body.
            # Also accept form bodies for other clients, rejecting conflicts.
            if any(key in query and query[key] != value for key, value in form.items()):
                raise ValueError('conflicting token parameters')
            grant = query | form
            if grant.get('grant_type') != 'authorization_code':
                raise ValueError('unsupported token grant')
            token = IDENTITIES.exchange_token(grant.get('code', ''), grant.get('client_id', ''), check_psn)
            return json_answer('200 OK', {'access_token': token, 'token_type': 'Bearer',
                               'expires_in': 86400, 'id_token': ''})
        # UFC 3 asks /easo/auth/nv2/auth; fifa14 asks OSDK_EASW_AUTH_URL + nv2/auth = /easw/auth/nv2/auth
        # (answered with an empty body it retries every 50 ms forever).
        if url.path in ('/easo/auth/nv2/auth', '/easw/auth/nv2/auth'):
            # DirtySock's own HTTP (every request of a copy on another PC) carries no X-UFC3 headers:
            # the account is the one this address logged in as at /connect/auth.
            known = ADDRESS_ACCOUNTS.get((peer_ip, local_ip))
            if known and 'X-UFC3-Psn-Id' not in headers:
                headers = dict(headers)
                headers['X-UFC3-Psn-Id'] = str(known.id)
                headers['X-UFC3-Online-Id'] = known.name
            print(f'{stamp()} easo: login for {headers.get("X-UFC3-Online-Id", "Player")}', flush=True)
            return easo_login_answer(headers)
        if url.path.startswith('/aruba/'):
            return json_answer('200 OK', {'messages': []})
        # EA CMS (odt_cms, CMS_BASE_URL): content search, e.g. shared files of friends. A 404 sends
        # the game down an error path that, for a player across the internet with a friend online,
        # jumped into data and froze the main thread (EberVita, 27/11). An empty result instead:
        # SearchContentResult {count, files[]} as text/json.
        if url.path == '/cms/search':
            preview = body[:160].decode('utf-8', 'replace').replace('\n', ' ')
            print(f'{stamp()} cms: search ({len(body)} bytes: {preview}) -> no files', flush=True)
            raw = b'{"count":0,"files":[]}'
            return (b'HTTP/1.1 200 OK\r\nContent-Type: text/json\r\nContent-Length: '
                    + str(len(raw)).encode() + b'\r\nConnection: close\r\n\r\n' + raw)
        if url.path == '/xmshd/search':
            preview = body[:180].decode('utf-8', 'replace').replace('\n', ' ')
            print(f'{stamp()} xmshd search {len(body)} bytes: {preview}', flush=True)
            return json_answer('200 OK', {'results': [], 'count': 0, 'totalCount': 0})
        if url.path == '/connect/tokeninfo':
            account, client_id = IDENTITIES.token_account(query.get('access_token', ''), check_psn)
            return json_answer('200 OK', {'client_id': client_id, 'scope': 'basic.identity basic.persona signin offline',
                'expires_in': 86400, 'pid_id': str(account.id), 'pid_type': 'NUCLEUS',
                'user_id': str(account.id), 'persona_id': account.id, 'is_underage': False,
                'stopProcess': 'OFF', 'telemetry_id': str(account.id)})
    except ValueError as error:
        print(f'{stamp()} nucleus: rejected {url.path}: {error}; '
              f'form fields={sorted(form)}, query fields={sorted(query)}, '
              f'content type={headers.get("Content-Type", "")}', flush=True)
        return json_answer('400 Bad Request', {'error': 'invalid_grant'})
    # fifa14 boot/store config files (DIME routing, FUT boot config) named by the client config URLs.
    static = fifa14_static_file(url.path)
    if static is not None:
        name, raw = static
        print(f'{stamp()} web: {url.path} -> {name} ({len(raw)} B)', flush=True)
        return (f'HTTP/1.1 200 OK\r\nContent-Type: text/xml; charset=utf-8\r\nContent-Length: {len(raw)}\r\n'
                'Connection: close\r\n\r\n').encode() + raw
    # Ultimate Team (FUT) web service: everything not handled above goes to the FUT router.
    try:
        fifa14_fut = fut_module()
        easw = {k: v for k, v in headers.items() if k.lower().startswith('easw') and 'token' not in k.lower()}
        if easw:
            print(f'{stamp()} fut: request headers {easw}', flush=True)
        result = fifa14_fut.handle(method, url.path, query, headers, body, peer_ip)
    except Exception as error:  # noqa: BLE001 - never let FUT break the HTTP server
        print(f'{stamp()} fut: error on {url.path}: {error}', flush=True)
        result = None
    if result is not None:
        fut_body, fut_status, note = result
        print(f'{stamp()} {method} {url.path} -> {note}', flush=True)
        return fut_response(fut_body, fut_status)
    # unknown routes used to answer 404 silently (a client waiting on one left no trace)
    shown = body[:300].decode('utf-8', 'replace') if body else ''
    print(f'{stamp()} 404 (no route): {method} {url.path}{"?" + url.query if url.query else ""}'
          f'{" body " + shown if shown else ""}', flush=True)
    return b'HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, port: int):
    if port == BLAZE_PORT:
        return await blaze(reader, writer)
    try:
        if port in (REDIRECTOR_PORT, FIFA14_REDIRECTOR_PORT):
            return await redirector(reader, writer)
        data = await read_http_request(reader)
        # Log the route rather than embedded OAuth credentials and tokens.
        target = data.split(b'\r\n', 1)[0].split(b' ')
        route = target[1].split(b'?', 1)[0] if len(target) >= 2 else b'?'
        if fifa14_presence.handles(route):
            # PSN presence/sessions/invitations between players (polled every second: not logged)
            writer.write(fifa14_presence.answer(data, IDENTITIES, ONLINE,
                                                lambda text: print(f'{stamp()} {text}', flush=True)))
            await writer.drain()
            return
        print(f'{stamp()} port {port}: HTTP {route.decode("latin-1")}', flush=True)
        writer.write(nucleus_answer(data, (writer.get_extra_info('sockname') or ('',))[0],
                                    (writer.get_extra_info('peername') or ('',))[0]))
        await writer.drain()
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
            ConnectionError, ValueError) as error:
        print(f'{stamp()} port {port}: request rejected ({type(error).__name__})', flush=True)
    finally:
        await close_writer(writer)


class QosProbe(asyncio.DatagramProtocol):
    """QoS ping site (UDP): logs each probe and echoes it back unchanged (protocol under study)."""

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        print(f'{stamp()} qos: {len(data)} B from {addr[0]}:{addr[1]}: {data[:64].hex(" ")}', flush=True)
        self.transport.sendto(data, addr)


DEMANGLER_PORT = 10000


class Demangler(asyncio.DatagramProtocol):
    """demangler.ea.com UDP :10000: DirtySDK ProtoMangle's rendezvous, where a peer-to-peer client
    learns the address to reach its peer (FIFA 15 revival notes: plaintext UDP). Logged while the
    protocol is studied; nothing is answered yet."""

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        text = data[:160].decode('latin-1')
        print(f'{stamp()} demangler: {len(data)} B from {addr[0]}:{addr[1]}: {text!r} | {data[:48].hex(" ")}',
              flush=True)


def fifa14_tls_context():
    """fifa14: the gosredirector is TLS. Our certificate copies EA's OTG3 CA identity and is
    trusted because fifa14_online_patch.py swapped EA's CA key for ours in the game. The game
    offers only old RSA ciphers (RC4, AES-CBC-SHA) over TLS 1.1, so allow them (SECLEVEL 0)."""
    import ssl
    certs = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fifa14-online')
    # DirtySDK already holds the CA (we patched its key in): send only the server leaf, not the CA.
    chain, key = os.path.join(certs, 'leaf_cert.pem'), os.path.join(certs, 'leaf_key.pem')
    if not (os.path.exists(chain) and os.path.exists(key)):
        print(f'{stamp()} WARNING: {certs} has no certificate; run tools/fifa14-online/make-certs '
              f'(fifa14 redirector TLS disabled)', flush=True)
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    try:
        ctx.set_ciphers('ALL:@SECLEVEL=0')
    except ssl.SSLError:
        pass
    ctx.check_hostname = False
    ctx.load_cert_chain(chain, key)
    return ctx


async def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--ports', default='42230,42127,40443,40080,10041,10744,17502,3658')  # 443/80 arrive at +40000
    p.add_argument('--bind', default='0.0.0.0',
                   help='address(es) to listen on, comma separated (e.g. 127.0.0.1,127.0.0.2: two game '
                        'copies on one PC, each with its own BB_ONLINE_SERVER, are told apart by address)')
    args = p.parse_args()
    # Accounts kept beside the FUT clubs (fut_profile_<id>.json): ids stay the players' own.
    fut_profile = os.environ.get('BB_FUT_PROFILE') or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), '..', 'out', 'fifa14-data', 'fut_profile.json')
    fut_dir = os.path.dirname(os.path.abspath(fut_profile))
    # Everything the window shows also goes to <dados>/logs/servidor-<date>.log (players send it
    # when something breaks; the window's text is lost when it closes). BB_SERVER_LOG=0: off.
    if os.environ.get('BB_SERVER_LOG', '1') != '0':
        try:
            import time as _time
            log_dir = os.path.join(fut_dir, 'logs')
            os.makedirs(log_dir, exist_ok=True)
            log_file = open(os.path.join(log_dir, _time.strftime('servidor-%Y%m%d-%H%M%S.log')),
                            'a', encoding='utf-8', buffering=1)

            class _Tee:
                def __init__(self, a, b):
                    self.a, self.b = a, b

                def write(self, s):
                    self.a.write(s)
                    try:
                        self.b.write(s)
                    except (OSError, ValueError):
                        pass
                    return len(s)

                def flush(self):
                    self.a.flush()
                    try:
                        self.b.flush()
                    except (OSError, ValueError):
                        pass

                def __getattr__(self, name):
                    return getattr(self.a, name)
            sys.stdout = _Tee(sys.stdout, log_file)
            sys.stderr = _Tee(sys.stderr, log_file)
        except OSError as error:
            print(f'server log file not opened: {error}', flush=True)
    IDENTITIES.persist_to(os.path.join(fut_dir, 'accounts.json'))

    def clubs_on_this_server():
        # {account id: player name} of every saved FUT club (names from fut_sessions.json)
        import glob, json, re
        try:
            with open(os.path.join(fut_dir, 'fut_sessions.json'), encoding='utf-8') as f:
                names = json.load(f).get('names', {})
        except (OSError, ValueError, AttributeError):
            names = {}
        clubs = {}
        for path in glob.glob(os.path.join(fut_dir, 'fut_profile_*.json')):
            found = re.search(r'fut_profile_(\d+)\.json$', path)
            if found:
                clubs[int(found.group(1))] = names.get(found.group(1), '')
        return clubs
    IDENTITIES.claimed = clubs_on_this_server
    binds = [b for b in args.bind.split(',') if b]
    for host in binds:
        # Game copies on this PC (BB_FIFA_INSTANCE <n> talks to 127.0.0.<n>): their accounts exist
        # from the start, with the PSN account id their runtime derives from its player name
        # (copy 1: the default "Player 1"; copy n: "Player_<n>"), so friend lists name each other.
        last = host.split('.')[-1]
        if host.startswith('127.') and last.isdigit() and len(binds) > 1:
            n = int(last)
            raw = 'Player 1' if n == 1 else f'Player_{n}'
            account = IDENTITIES.account(fnv1a64(raw) & 0x7fffffffffffffff, f'Player_{n}', 1000000000 + n)
            print(f'{stamp()} local copy {n}: account {account.id} {account.name} (PSN {account.psn_id:#x})', flush=True)
    args.bind = binds if len(binds) > 1 else binds[0]
    tls = fifa14_tls_context()
    servers = []
    for port in (int(x) for x in args.ports.split(',') if x):
        try:
            # fifa14 uses TLS for the gosredirector (42127) and the Nucleus HTTPS endpoint
            # (443 -> 40443, accounts.ea.com); asyncio terminates it, handlers read plain data.
            ssl_ctx = tls if port in (FIFA14_REDIRECTOR_PORT, 40443) else None
            servers.append(await asyncio.start_server(
                lambda r, w, port=port: handle(r, w, port), args.bind, port, ssl=ssl_ctx))
            print(f'{stamp()} listening on {args.bind}:{port}' + (' (TLS)' if ssl_ctx else ''), flush=True)
        except OSError as error:
            for server in servers:
                server.close()
                await server.wait_closed()
            raise SystemExit(f'Cannot listen on {args.bind}:{port}: {error}') from error
    loop = asyncio.get_running_loop()
    for host in (args.bind if isinstance(args.bind, list) else [args.bind]):
        await loop.create_datagram_endpoint(QosProbe, local_addr=(host, QOS_PORT))
        await loop.create_datagram_endpoint(Demangler, local_addr=(host, DEMANGLER_PORT))
        print(f'{stamp()} qos ping site on udp {host}:{QOS_PORT}', flush=True)
    await asyncio.gather(game_maintenance(), *(s.serve_forever() for s in servers))


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
