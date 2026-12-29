# SPDX-License-Identifier: GPL-2.0-or-later
"""fifa14 GameManager (Blaze3, component 4): games between players on this server.

fifa14 speaks an older Blaze than UFC 3 (tools/ufc3_games.py): CreateGameRequest carries HNET/
GSET/GTYP/PMAX at the top level, the replicated game and player structs have other members and
host addresses are a list of NetworkAddress unions. Command, notification and TDF member names
come from the Blaze3 SDK schemas in Mk0M/Impulsum14 (Apache-2.0; its server does not implement
GameManager, this is our own). Same interface as ufc3_games: handle() returns (reply, notes),
notes are (writer, Frame) pairs the server sends after the reply.
"""
import itertools
import os
import time

from blaze_tdf import (INT, STRING, STRUCT, LIST, MAP, UNION, BLOB, OBJID, STRUCT_UNION, NOTIFICATION,
                       Frame, Struct, Union, encode_struct)

GAME_MANAGER = 4
USER_SESSIONS = 0x7802
# commands (GameManagerBase.json)
CREATE_GAME, DESTROY_GAME, ADVANCE_GAME_STATE, SET_GAME_SETTINGS = 1, 2, 3, 4
SET_PLAYER_CAPACITY, SET_PRESENCE_MODE, SET_GAME_ATTRIBUTES, SET_PLAYER_ATTRIBUTES = 5, 6, 7, 8
JOIN_GAME, REMOVE_PLAYER, FINALIZE_GAME_CREATION = 9, 11, 15
SET_PLAYER_CUSTOM_DATA, REPLAY_GAME, LEAVE_GAME_BY_GROUP = 18, 19, 22
UPDATE_GAME_SESSION, UPDATE_MESH_CONNECTION, GET_FULL_GAME_DATA = 26, 29, 103
START_MATCHMAKING, CANCEL_MATCHMAKING = 13, 14
# notifications
NOTIFY_GAME_REMOVED, NOTIFY_GAME_SETUP, NOTIFY_PLAYER_JOINING = 16, 20, 21
NOTIFY_JOINING_PLAYER_INITIATE_CONNECTIONS, NOTIFY_PLAYER_JOIN_COMPLETED = 22, 30
NOTIFY_PLAYER_REMOVED, NOTIFY_PLATFORM_HOST_INITIALIZED = 40, 71
NOTIFY_GAME_ATTRIB_CHANGE, NOTIFY_PLAYER_ATTRIB_CHANGE = 80, 90
NOTIFY_GAME_STATE_CHANGE, NOTIFY_GAME_SETTINGS_CHANGE = 100, 110
NOTIFY_GAME_PLAYER_STATE_CHANGE = 116
NOTIFY_MATCHMAKING_FAILED = 10
# MatchmakingResult (Impulsum14 Blaze3SDK)
SUCCESS_CREATED_GAME, SUCCESS_JOINED_NEW_GAME = 0, 1
SESSION_TIMED_OUT, SESSION_CANCELED = 3, 4
# GameState / PlayerState (Blaze3)
INITIALIZING, PRE_GAME, IN_GAME, POST_GAME = 1, 0x82, 0x83, 4
RESERVED, QUEUED, ACTIVE_CONNECTING, ACTIVE_MIGRATING, ACTIVE_CONNECTED = 0, 1, 2, 3, 4
# PlayerRemovedReason (Impulsum14 Blaze3SDK; these were one off before: 7 GROUP_LEFT reached the
# host when its opponent quit, and it tore its game link down while still sending on it: crash)
BLAZESERVER_CONN_LOST, GAME_DESTROYED, PLAYER_LEFT = 2, 4, 6
# GameDestructionReason (NotifyGameRemoved REAS)
SYS_GAME_ENDING, HOST_LEAVING = 0, 2
ERR_SYSTEM, ERR_COMMAND_NOT_FOUND, ERR_INVALID_GAME_ID = 0x40010000, 0x40030000, 0x00020004

# The joiner's GameSetupReason (FIFA14_JOIN_SETUP): 'dataless' (default) = member 0
# DatalessSetupContext DCTX 1 JOIN_GAME_SETUP_CONTEXT: the client (0x1c60bd0) finds its join job by
# game id and hands it the setup, so FIFA's join operation completes (invitation status 12,
# INVITE_SESSION_JOIN_COMPLETE). 'indirect' = member 2 IndirectJoinGameSetupContext: the game is
# set up without the job, which never completes ("This game session is no longer available").
JOIN_SETUP = os.environ.get('FIFA14_JOIN_SETUP', 'dataless')

_game_ids = itertools.count(1)
_reporting_ids = itertools.count(1 << 32)
GAMES = {}


class GameError(ValueError):
    def __init__(self, message, code=ERR_SYSTEM):
        super().__init__(message)
        self.code = code


def field(request, tag, default=None):
    item = (request or {}).get(tag)
    return item[1] if isinstance(item, tuple) and len(item) == 2 else default


def string_map(value):
    """A decoded MAP (key type, value type, pairs) of strings as a list of pairs."""
    if isinstance(value, tuple) and len(value) == 3:
        return [(str(k), str(v)) for k, v in value[2]]
    return []


def live(writer):
    return writer is not None and not writer.is_closing()


def describe(pnet):
    try:
        body = pnet.value
        parts = []
        for tag in ('EXIP', 'INIP'):
            ip = body[tag][1]
            n, port = ip['IP'][1], ip['PORT'][1]
            parts.append(f'{tag} {n >> 24 & 255}.{n >> 16 & 255}.{n >> 8 & 255}.{n & 255}:{port}')
        return ', '.join(parts)
    except (AttributeError, KeyError, TypeError, IndexError):
        return repr(pnet)


def with_external(pnet):
    """An IpPairAddress whose external address is unset (EXIP 0.0.0.0:0, the client does not know
    it) gets its internal one there, as a server that sees the client on that address would set:
    the P2P layer connects to the external address."""
    try:
        body = Struct(pnet.value)
        ex, inside = body['EXIP'][1], body['INIP'][1]
        if ex['IP'][1] == 0 and inside['IP'][1]:
            body['EXIP'] = (STRUCT, Struct(IP=inside['IP'], MACI=ex.get('MACI', (INT, 0)), PORT=inside['PORT']))
            return Union(pnet.member, pnet.tag, pnet.type, body)
    except (AttributeError, KeyError, TypeError):
        pass
    return pnet


def version_hash(version: str) -> int:
    """GameProtocolVersionHash (GPVH) of a protocol version string, as Blaze clients compute it
    (64-bit FNV-1 with the 32-bit constants; PocketRelay's compute_version_hash)."""
    h = 2166136261
    for b in version.encode():
        h = ((h * 16777619) & 0xffffffffffffffff) ^ b
    return h


def ext_data(account, pnet, gid=0):
    """UserSessionExtendedData: address, QoS, and ULST, the user's groups: its connection group
    and, in a game, the game (GameManager object type 1)."""
    groups = [(USER_SESSIONS, 2, account.id)] + ([(GAME_MANAGER, 1, gid)] if gid else [])
    return Struct(ADDR=(UNION, pnet or Union()), BPS=(STRING, 'local'),
                  QDAT=(STRUCT, Struct(DBPS=(INT, 0), NATT=(INT, 0), UBPS=(INT, 0))),
                  ULST=(LIST, (OBJID, groups)))


def ext_update(account, pnet, gid):
    """UserSessions notification 1 UserSessionExtendedDataUpdate {DATA, USID}."""
    return Frame(USER_SESSIONS, 1, 0, NOTIFICATION,
                 encode_struct(Struct(DATA=(STRUCT, ext_data(account, pnet, gid)), USID=(INT, account.id))))


def user_updated(account):
    """UserSessions notification 5 UserUpdated: SUBSCRIBED | ONLINE."""
    return Frame(USER_SESSIONS, 5, 0, NOTIFICATION, encode_struct(Struct(FLGS=(INT, 3), ID=(INT, account.id))))


class Player:
    def __init__(self, account, writer, pnet, slot):
        self.account, self.writer, self.pnet, self.slot = account, writer, with_external(pnet), slot
        self.state = ACTIVE_CONNECTING
        self.attributes = []
        self.slot_type = 0  # SlotType: 0 public, 1 private (the request's SLOT)
        self.joined_at = int(time.time() * 1_000_000)

    def replicated(self, game) -> Struct:
        """ReplicatedGamePlayer."""
        a = self.account
        return Struct(
            # CONG/CSID: the player's connection group (its account id, what updateMeshConnection
            # names in SCG/TCG) and connection slot; ConnApi finds its peers by them (the FIFA 15/17
            # revival servers found the joiner leaves without them)
            BLOB=(BLOB, b''), CONG=(INT, a.id), CSID=(INT, self.slot),
            EXID=(INT, a.psn_id), GID=(INT, game.gid), LOC=(INT, 1701729619),
            NAME=(STRING, a.name), PATT=(MAP, (STRING, STRING, self.attributes)), PID=(INT, a.id),
            PNET=(UNION, self.pnet), SID=(INT, self.slot), SLOT=(INT, self.slot_type), STAT=(INT, self.state),
            TIDX=(INT, 0), TIME=(INT, self.joined_at), UGID=(OBJID, (USER_SESSIONS, 2, a.id)), UID=(INT, a.id))


class Game:
    def __init__(self, request, host):
        self.gid = next(_game_ids)
        self.gsid = next(_reporting_ids)
        self.request = request
        self.attributes = string_map(field(request, 'ATTR'))
        self.criteria = string_map(field(request, 'CRIT'))
        self.gset = field(request, 'GSET', 0)
        self.gtype = field(request, 'GTYP', '')
        self.capacity = field(request, 'PMAX', 2) or 2
        pcap = field(request, 'PCAP', (INT, [self.capacity, 0, 0, 0]))[1]
        self.slots = list(pcap) or [self.capacity, 0, 0, 0]
        self.topology = field(request, 'NTOP', 130)
        self.presence = field(request, 'PRES', 1)
        self.voip = field(request, 'VOIP', 2)
        self.version = field(request, 'VSTR', '')
        self.tids = field(request, 'TIDS', (INT, [65534]))[1] or [65534]
        self.state = INITIALIZING
        self.uuid = f'fifa14-local-{self.gid:08x}'
        self.np_session = ''  # NPSI: the host's PSN session id (finalizeGameCreation)
        self.links = set()  # (from account, to account) mesh links reported connected
        self.pending_guest = None  # matchmaking: (player, search) told once the host finalizes
        host.state = ACTIVE_CONNECTED
        self.host = host
        self.players = [host]

    def data(self) -> Struct:
        """ReplicatedGameData."""
        h = self.host.account.id
        host = Struct(CONG=(INT, h), CSID=(INT, self.host.slot), HPID=(INT, h), HSES=(INT, h),
                      HSLT=(INT, self.host.slot))
        return Struct(
            ADMN=(LIST, (INT, [self.host.account.id])),
            ATTR=(MAP, (STRING, STRING, self.attributes)),
            CAP=(LIST, (INT, self.slots)), CRIT=(MAP, (STRING, STRING, self.criteria)),
            GID=(INT, self.gid), GNAM=(STRING, self.host.account.name), GPVH=(INT, version_hash(self.version)),
            GSET=(INT, self.gset), GSID=(INT, self.gsid), GSTA=(INT, self.state),
            GTYP=(STRING, self.gtype),
            # GURL (mGameStatusUrl, Game+0x7a0 on the client): a client that is not the host starts its
            # game network only when it is not empty (0x1c66e14 sets the 'no network' flag otherwise)
            GURL=(STRING, field(self.request, 'GURL', '') or f'http://local/fifa14/game/{self.gid}'),
            HNET=(LIST, (STRUCT_UNION, [self.host.pnet])),
            # NPSI (mNpSessionId, Game+0x7a0 on the client): the PSN session the game belongs to; a
            # client that is not the host starts its game network only when it is set (0x1c66e14)
            NPSI=(STRING, self.np_session),
            HSES=(INT, self.host.account.id), IGNO=(INT, field(self.request, 'IGNO', 0)),
            MATR=(MAP, (STRING, STRING, [])), MCAP=(INT, self.capacity),
            NQOS=(STRUCT, Struct(DBPS=(INT, 0), NATT=(INT, 0), UBPS=(INT, 0))),
            NRES=(INT, 0), NTOP=(INT, self.topology),
            # PGID: the persisted game id. A client that is not the host starts its game network only
            # with a non-empty one (Game+0x7a0, checked at 0x1c66e14); the host does without
            PGID=(STRING, self.uuid), PGSR=(BLOB, self.uuid.encode()[:16]),
            PHST=(STRUCT, host), PRES=(INT, self.presence), PSAS=(STRING, 'local'),
            QCAP=(INT, 0), SEED=(INT, self.gid * 7919), TCAP=(INT, 0), THST=(STRUCT, host),
            TIDS=(LIST, (INT, self.tids)), UUID=(STRING, self.uuid), VOIP=(INT, self.voip),
            VSTR=(STRING, self.version), XNNC=(BLOB, b''), XSES=(BLOB, b''),
            # DHST: the (dedicated/topology) host by connection group; past INITIALIZING the client
            # keys the host by DHST.CONG (FIFA 17 revival notes), so a joiner needs it
            **({'DHST': (STRUCT, host)} if self.state != INITIALIZING else {}))

    def setup(self, context=0, mm=None) -> bytes:
        """NotifyGameSetup: the game, its roster and why (GameSetupReason).

        Created: member 0 DatalessSetupContext, DCTX 0. Joined (JOIN_SETUP): member 0 DCTX 1, or
        member 2 IndirectJoinGameSetupContext. The client's GameManager (0x1c60bd0) hands a
        Dataless JOIN setup to its pending join job (found by game id) and leaves the game when
        there is none (the job is cancelled when FIFA's join operation ends: JOIN_GAME_TIMEOUT);
        an indirect join is set up as is, without completing the join job.
        """
        if mm is not None:
            # matchmaking: member 3 MatchmakingSetupContext {FIT, MAXF, MSID, RSLT, USID}
            msid, result, uid = mm
            reason = Union(3, 'VALU', STRUCT, Struct(FIT=(INT, 100), MAXF=(INT, 100), MSID=(INT, msid),
                                                     RSLT=(INT, result), USID=(INT, uid)))
        elif context == 1 and JOIN_SETUP != 'dataless':
            # RPVC 0: no client version check before the network starts (FIFA 17 revival notes)
            reason = Union(2, 'VALU', STRUCT, Struct(RPVC=(INT, 0)))
        else:
            reason = Union(0, 'VALU', STRUCT, Struct(DCTX=(INT, context)))
        return encode_struct(Struct(
            GAME=(STRUCT, self.data()),
            PROS=(LIST, (STRUCT, [p.replicated(self) for p in self.players])),
            QUEU=(LIST, (STRUCT, [])), REAS=(UNION, reason)))

    def find(self, account_id):
        return next((p for p in self.players if p.account.id == account_id), None)


def addr_of(pnet):
    """(ip int, port) of a player's IpPairAddress internal address."""
    try:
        ip = pnet.value['INIP'][1]
        return ip['IP'][1], ip['PORT'][1]
    except (AttributeError, KeyError, TypeError):
        return 0, 0


def demangle(my_ip: int, my_port: int, log):
    """DirtySDK ProtoMangle rendezvous (demangler.ea.com, HTTP GET /getPeerAddress, TCP 3658 in
    fifa14): the address of the other player in the requester's game. The requester is the game
    player whose internal address is myIP (ports alike: every copy uses 3659)."""
    for game in GAMES.values():
        me = next((p for p in game.players if addr_of(p.pnet)[0] == my_ip), None)
        if not me:
            continue
        other = next((p for p in game.players if p is not me), None)
        if other:
            ip, port = addr_of(other.pnet)
            log(f'demangler: {me.account.name} -> peer {other.account.name} '
                f'{ip >> 24 & 255}.{ip >> 16 & 255}.{ip >> 8 & 255}.{ip & 255}:{port}')
            return ip, port
    return None


def note(players, command, body):
    frame = Frame(GAME_MANAGER, command, 0, NOTIFICATION, encode_struct(body))
    return [(p.writer, frame) for p in players if live(p.writer)]


def game_of(account_id):
    return next((g for g in GAMES.values() if g.find(account_id)), None)


def remove(game, player, log, reason=PLAYER_LEFT):
    notes = note(game.players, NOTIFY_PLAYER_REMOVED,
                 Struct(CNTX=(INT, 0), GID=(INT, game.gid), PID=(INT, player.account.id), REAS=(INT, reason)))
    game.players.remove(player)
    game.links = {link for link in game.links if player.account.id not in link}
    if not game.players or player is game.host:
        notes += destroy(game, log, HOST_LEAVING)
    log(f'fifa14 game {game.gid}: {player.account.name} left')
    return notes


def destroy(game, log, reason=SYS_GAME_ENDING):
    GAMES.pop(game.gid, None)
    notes = note(game.players, NOTIFY_GAME_REMOVED, Struct(GID=(INT, game.gid), REAS=(INT, reason)))
    game.players = []
    log(f'fifa14 game {game.gid} removed')
    return notes


def leave(account_id, log, reason=BLAZESERVER_CONN_LOST, writer=None):
    drop_searches(account_id, writer)
    game = game_of(account_id)
    player = game.find(account_id) if game else None
    if not player or (writer is not None and player.writer is not writer):
        return []
    return remove(game, player, log, reason)


def user_added(account, pnet):
    """UserSessions NotifyUserAdded for another player of the game (UserIdentification, Blaze3)."""
    user = Struct(AID=(INT, account.id), ALOC=(INT, 1701729619), EXBB=(BLOB, b''),
                  EXID=(INT, account.psn_id), ID=(INT, account.id), NAME=(STRING, account.name))
    data = ext_data(account, pnet)
    return encode_struct(Struct(DATA=(STRUCT, data), USER=(STRUCT, user)))


# ---- matchmaking (startMatchmaking 13 / cancelMatchmaking 14) ----
# A player who searches waits in SEARCHES; the next one whose search asks for the same kind of
# game (the exact-match rules below) gets a game made by the server: the one who waited is its
# host (RSLT SUCCESS_CREATED_GAME), the newcomer joins it (SUCCESS_JOINED_NEW_GAME). Both get
# NotifyGameSetup with a MatchmakingSetupContext; from there the game runs as an invited one
# (finalizeGameCreation, demangler, updateMeshConnection). A search nobody matches ends with
# NotifyMatchmakingFailed SESSION_TIMED_OUT after its duration (DUR, seconds).
MATCH_RULES = ('OSDK_gameMode', 'OSDK_coop', 'OSDK_rosterVersion', 'OSDK_arenaChallengeId',
               'OSDK_sponsoredEventId', 'OSDK_roomId', 'OSDK_categoryId', 'OSDK_clubId')
_search_ids = itertools.count(1)
SEARCHES = []


class Search:
    def __init__(self, account, writer, request, msid):
        self.account, self.writer, self.request, self.msid = account, writer, request, msid
        self.rules = rules_of(request)
        self.key = tuple(self.rules.get(name, '') for name in MATCH_RULES)
        duration = field(request, 'DUR', 30) or 30
        self.deadline = time.monotonic() + min(max(duration, 20), 300)


def rules_of(request):
    """{rule name: first value} of the request's CRIT.RLST (OSDK_gameMode -> '81', ...)."""
    out = {}
    crit = field(request, 'CRIT', None)
    listed = field(crit, 'RLST', None) if crit else None
    for rule in (listed[1] if isinstance(listed, tuple) and len(listed) == 2 else []):
        values = field(rule, 'VALU', None)
        values = values[1] if isinstance(values, tuple) and len(values) == 2 else []
        out[str(field(rule, 'NAME', ''))] = str(values[0]) if values else ''
    return out


def mm_failed(search, result):
    frame = Frame(GAME_MANAGER, NOTIFY_MATCHMAKING_FAILED, 0, NOTIFICATION, encode_struct(Struct(
        MAXF=(INT, 100), MSID=(INT, search.msid), RSLT=(INT, result), USID=(INT, search.account.id))))
    return [(search.writer, frame)] if live(search.writer) else []


def drop_searches(account_id, writer=None):
    for search in [x for x in SEARCHES if x.account.id == account_id and (writer is None or x.writer is writer)]:
        SEARCHES.remove(search)


def expire(log, now=None):
    """Searches past their duration (or whose player is gone) end."""
    now = time.monotonic() if now is None else now
    notes = []
    for search in list(SEARCHES):
        if not live(search.writer) or now >= search.deadline:
            SEARCHES.remove(search)
            if live(search.writer):
                log(f'fifa14 matchmaking: {search.account.name} found nobody (session {search.msid})')
                notes += mm_failed(search, SESSION_TIMED_OUT)
    return notes


def matchmade_game(waiting, newcomer, log):
    """The game of two matched searches: the waiting player hosts it."""
    request = Struct(waiting.request)
    request['ATTR'] = (MAP, (STRING, STRING, sorted(waiting.rules.items())))
    request['VSTR'] = (STRING, field(waiting.request, 'GVER', '') or field(waiting.request, 'VSTR', ''))
    request['PMAX'] = (INT, 2)
    request.pop('CRIT', None)
    host = Player(waiting.account, waiting.writer, field(waiting.request, 'PNET', Union()), 0)
    game = Game(request, host)
    guest = Player(newcomer.account, newcomer.writer, field(newcomer.request, 'PNET', Union()), 1)
    game.players.append(guest)
    GAMES[game.gid] = game
    log(f'fifa14 matchmaking: game {game.gid}: {host.account.name} (host, {describe(host.pnet)}) '
        f'vs {guest.account.name} ({describe(guest.pnet)}), rules {dict(waiting.rules)}')
    # The host is told now. The guest only once the host has finalized the game: a client that is
    # not the host starts its game network only when the game names the host's PSN session (NPSI,
    # Game+0x7a0, 0x1c66e14), which arrives with finalizeGameCreation. Told before, the guest kept
    # "searching" (no EVENT after EVENT_MATCHUP_SENT) while the host went on alone.
    notes = [(host.writer, Frame(USER_SESSIONS, 2, 0, NOTIFICATION, user_added(guest.account, guest.pnet))),
             (host.writer, user_updated(guest.account)),
             (host.writer, Frame(GAME_MANAGER, NOTIFY_GAME_SETUP, 0, NOTIFICATION,
                                 game.setup(0, (waiting.msid, SUCCESS_CREATED_GAME, host.account.id)))),
             (host.writer, ext_update(host.account, host.pnet, game.gid))]
    game.pending_guest = (guest, newcomer)
    return notes


def tell_guest(game, log):
    """The matched guest's game setup (with the host's NPSI) and the host-ready notice."""
    guest, search = game.pending_guest
    game.pending_guest = None
    host = game.host
    log(f'fifa14 matchmaking: game {game.gid}: {guest.account.name} told (PSN session {game.np_session or "-"})')
    notes = [(guest.writer, Frame(USER_SESSIONS, 2, 0, NOTIFICATION, user_added(host.account, host.pnet))),
             (guest.writer, user_updated(host.account)),
             (guest.writer, Frame(GAME_MANAGER, NOTIFY_GAME_SETUP, 0, NOTIFICATION,
                                  game.setup(0, (search.msid, SUCCESS_JOINED_NEW_GAME, guest.account.id))))]
    for member in game.players:
        notes += [(p.writer, ext_update(member.account, member.pnet, game.gid)) for p in game.players if live(p.writer)]
    return [(w, f) for w, f in notes if live(w)]


def matchmake(request, account, writer, log):
    notes = leave(account.id, log, PLAYER_LEFT)
    drop_searches(account.id)
    notes += expire(log)
    me = Search(account, writer, request, next(_search_ids))
    reply = encode_struct(Struct(MSID=(INT, me.msid)))
    other = next((x for x in SEARCHES if x.key == me.key and x.account.id != account.id and live(x.writer)), None)
    if other is None:
        SEARCHES.append(me)
        log(f'fifa14 matchmaking: {account.name} searching (session {me.msid}, mode '
            f'{me.rules.get("OSDK_gameMode", "?")}, {int(me.deadline - time.monotonic())} s)')
        return reply, notes
    SEARCHES.remove(other)
    return reply, notes + matchmade_game(other, me, log)


def handle(command, request, account, writer, peer_ip, log):
    request = request or Struct()
    notes = []
    if command == START_MATCHMAKING:
        return matchmake(request, account, writer, log)
    if command == CANCEL_MATCHMAKING:
        msid = field(request, 'MSID', 0)
        for search in [x for x in SEARCHES if x.account.id == account.id and (not msid or x.msid == msid)]:
            SEARCHES.remove(search)
            log(f'fifa14 matchmaking: {account.name} cancelled (session {search.msid})')
            notes += mm_failed(search, SESSION_CANCELED)
        return b'', notes
    if command == CREATE_GAME:
        hnet = field(request, 'HNET', (STRUCT_UNION, []))[1]
        pnet = hnet[0] if hnet else Union()
        notes += leave(account.id, log, PLAYER_LEFT)
        host = Player(account, writer, pnet, 0)
        # a friendly by invitation has only private slots (PCAP [0, 2, ...]) and SLOT 1: the
        # roster must put the players in them, or the joining client drops the game
        host.slot_type = field(request, 'SLOT', 0)
        game = Game(request, host)
        GAMES[game.gid] = game
        log(f'fifa14 game {game.gid} created by {account.name} ({game.gtype}, GSET {game.gset}, '
            f'{game.capacity} seats, address {describe(pnet)}, attributes {dict(game.attributes)})')
        notes.append((writer, Frame(GAME_MANAGER, NOTIFY_GAME_SETUP, 0, NOTIFICATION, game.setup(0))))
        notes.append((writer, ext_update(account, host.pnet, game.gid)))
        return encode_struct(Struct(GID=(INT, game.gid))), notes

    if command == JOIN_GAME:
        game = GAMES.get(field(request, 'GID', 0))
        if not game:
            raise GameError(f'no game {field(request, "GID", 0)}', ERR_INVALID_GAME_ID)
        if game.find(account.id):
            return encode_struct(Struct(GID=(INT, game.gid), JGS=(INT, 0))), []
        notes += leave(account.id, log, PLAYER_LEFT)
        pnet = field(request, 'PNET', Union())
        slot = max(p.slot for p in game.players) + 1
        player = Player(account, writer, pnet, slot)
        player.attributes = string_map(field(request, 'ATTR'))
        player.slot_type = field(request, 'SLOT', 0)
        others = list(game.players)
        game.players.append(player)
        log(f'fifa14 game {game.gid}: {account.name} joins (slot {slot}, address {describe(pnet)})')
        # the others learn about the newcomer (user + joining player); the newcomer gets the game
        # and the users already in it
        # as PocketRelay (ME3, Blaze3): each side gets the other user (added + updated), the others
        # the joining player, the joiner the game; then everyone's extended data names the game
        for other in others:
            notes.append((other.writer, Frame(USER_SESSIONS, 2, 0, NOTIFICATION, user_added(account, player.pnet))))
            notes.append((other.writer, user_updated(account)))
            notes.append((writer, Frame(USER_SESSIONS, 2, 0, NOTIFICATION, user_added(other.account, other.pnet))))
            notes.append((writer, user_updated(other.account)))
        notes += note(others, NOTIFY_PLAYER_JOINING, Struct(GID=(INT, game.gid), PDAT=(STRUCT, player.replicated(game))))
        # the joining player gets the game as NotifyGameSetup with JOIN_GAME_SETUP_CONTEXT (1);
        # NotifyJoiningPlayerInitiateConnections is for players promoted from a queue
        notes.append((writer, Frame(GAME_MANAGER, NOTIFY_GAME_SETUP, 0, NOTIFICATION, game.setup(1))))
        # the host is ready: the joiner's ConnApi starts connecting (FIFA 17 revival server order)
        notes.append((writer, Frame(GAME_MANAGER, NOTIFY_PLATFORM_HOST_INITIALIZED, 0, NOTIFICATION,
                                    encode_struct(Struct(GID=(INT, game.gid), PHID=(INT, game.host.account.id),
                                                         PHST=(INT, 0))))))
        for member in game.players:
            notes += [(p.writer, ext_update(member.account, member.pnet, game.gid)) for p in game.players if live(p.writer)]
        return encode_struct(Struct(GID=(INT, game.gid), JGS=(INT, 0))), notes

    game = GAMES.get(field(request, 'GID', 0)) or game_of(account.id)
    if command == FINALIZE_GAME_CREATION and game:
        game.np_session = field(request, 'NPSI', '') or game.np_session
        log(f'fifa14 game {game.gid}: PSN session {game.np_session or "-"}')
        out = tell_guest(game, log) if game.pending_guest and account.id == game.host.account.id else []
        return b'', out + note(game.players, NOTIFY_PLATFORM_HOST_INITIALIZED,
                               Struct(GID=(INT, game.gid), PHID=(INT, game.host.account.id), PHST=(INT, 0)))
    if command in (FINALIZE_GAME_CREATION, UPDATE_GAME_SESSION, SET_PLAYER_CUSTOM_DATA):
        return b'', []
    if not game:
        raise GameError(f'command {command} for no game', ERR_INVALID_GAME_ID)

    if command == ADVANCE_GAME_STATE:
        game.state = field(request, 'GSTA', game.state)
        log(f'fifa14 game {game.gid}: state {game.state:#x}')
        return b'', note(game.players, NOTIFY_GAME_STATE_CHANGE, Struct(GID=(INT, game.gid), GSTA=(INT, game.state)))

    if command == SET_GAME_SETTINGS:
        game.gset = field(request, 'GSET', game.gset)
        return b'', note(game.players, NOTIFY_GAME_SETTINGS_CHANGE, Struct(ATTR=(INT, game.gset), GID=(INT, game.gid)))

    if command == SET_GAME_ATTRIBUTES:
        changed = dict(game.attributes)
        changed.update(string_map(field(request, 'ATTR')))
        game.attributes = sorted(changed.items())
        return b'', note(game.players, NOTIFY_GAME_ATTRIB_CHANGE,
                         Struct(ATTR=(MAP, (STRING, STRING, string_map(field(request, 'ATTR')))), GID=(INT, game.gid)))

    if command == SET_PLAYER_ATTRIBUTES:
        player = game.find(field(request, 'PID', account.id)) or game.find(account.id)
        attrs = string_map(field(request, 'ATTR'))
        if player:
            changed = dict(player.attributes)
            changed.update(attrs)
            player.attributes = sorted(changed.items())
        return b'', note(game.players, NOTIFY_PLAYER_ATTRIB_CHANGE,
                         Struct(ATTR=(MAP, (STRING, STRING, attrs)), GID=(INT, game.gid), PID=(INT, account.id)))

    if command == UPDATE_MESH_CONNECTION:
        # fifa14: SCG/TCG source and target connection groups (UserSessions 0x7802 type 2, the
        # account id), STAT PlayerNetConnectionStatus (0 disconnected, 1 establishing, 2 connected).
        # A player becomes ACTIVE_CONNECTED (join completed) once every link between it and the
        # others is reported connected from BOTH ends, as a Blaze server does. Completing the join
        # on the joiner's report alone raced the host's own report (~100 ms later): the host then
        # never raised EVENT_GAME_PEERS_CONNECTED, sent no pre-game sync data, and the joiner
        # stayed on 'Loading' in the lobby.
        target = (field(request, 'TCG', (0, 0, 0)) or (0, 0, 0))[2]
        status = field(request, 'STAT', 0)
        log(f'fifa14 game {game.gid}: mesh update from {account.name}: target {target}, status {status}')
        out = []
        if status == 2:
            game.links.add((account.id, target))
        else:
            game.links.discard((account.id, target))
        if status == 2:
            for pid in (account.id, target):
                player = game.find(pid)
                others = [p.account.id for p in game.players if p.account.id != pid]
                linked = all((pid, q) in game.links and (q, pid) in game.links for q in others)
                if player and player.state != ACTIVE_CONNECTED and linked:
                    player.state = ACTIVE_CONNECTED
                    out += note(game.players, NOTIFY_GAME_PLAYER_STATE_CHANGE,
                                Struct(GID=(INT, game.gid), PID=(INT, pid), STAT=(INT, ACTIVE_CONNECTED)))
                    out += note(game.players, NOTIFY_PLAYER_JOIN_COMPLETED, Struct(GID=(INT, game.gid), PID=(INT, pid)))
        return b'', out

    if command in (REMOVE_PLAYER, LEAVE_GAME_BY_GROUP):
        player = game.find(field(request, 'PID', account.id)) or game.find(account.id)
        return b'', remove(game, player, log) if player else []

    if command == DESTROY_GAME:
        return encode_struct(Struct(GID=(INT, game.gid))), destroy(game, log)

    if command == GET_FULL_GAME_DATA:
        return b'', []
    return None
