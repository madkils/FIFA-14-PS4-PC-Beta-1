# SPDX-License-Identifier: GPL-2.0-or-later
"""Local identity chain: simulated PSN -> OAuth code/token -> UFC Blaze session.

LoginResponse/UserLoginInfo/PersonaDetails tags come from UFC's TDF reflection,
not an unmodified BF4 or Blaze3 login packet. This is a development LAN backend.
"""
from dataclasses import dataclass
import json
import os
import secrets
import time

from blaze_tdf import INT, STRING, BLOB, STRUCT, LIST, UNION, OBJID, Struct, Union, encode_struct

CLIENT_ID = 'UFC2018_PS4_CLIENT'
SERVER_ID = 'UFC2018_PS4_SERVER'
PS4_PLATFORM = 20  # UFC ClientPlatformType reflection: pc=4, ps4=20


@dataclass
class Account:
    id: int
    psn_id: int
    name: str


def clean_name(name, default='Player'):
    clean = ''.join(c for c in (name or '')[:16] if c.isascii() and (c.isalnum() or c in '_-'))
    return clean or default


class IdentityStore:
    def __init__(self):
        self.accounts = {}
        self.codes = {}
        self.tokens = {}
        self.path = None
        # Account ids that already own something on this server (a FUT club): {id: name or ''}.
        self.claimed = lambda: {}

    def persist_to(self, path):
        """Keeps the accounts in `path` (JSON): a player keeps his account id - and so his FUT
        club (fut_profile_<id>.json) - across server restarts, whoever signs in first. Before,
        ids went by sign-in order: the first player after a restart got 1000000001 and the
        club saved under it (27/11: a friend across the internet opened the host's club)."""
        self.path = path
        try:
            with open(path, encoding='utf-8') as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = {}
        for psn_hex, (account_id, name) in saved.items():
            psn_id = int(psn_hex, 16)
            self.accounts[psn_id] = Account(int(account_id), psn_id, clean_name(name))

    def save(self):
        if not self.path:
            return
        data = {f'{a.psn_id:016x}': [a.id, a.name] for a in self.accounts.values()}
        temporary = self.path + '.tmp'
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            with open(temporary, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=1, sort_keys=True)
            os.replace(temporary, self.path)
        except OSError:
            pass

    def account(self, psn_id, name, fixed_id=None):
        # fixed_id: a stable account id (fifa14 copies on one PC: 127.0.0.<n> is 10000000<n>, so the
        # first copy keeps the FUT club whatever copy boots first). Otherwise the next free id.
        if not 0 < psn_id < (1 << 63):
            raise ValueError('invalid simulated PSN account')
        if psn_id not in self.accounts:
            used = {a.id for a in self.accounts.values()}
            new_id = fixed_id if fixed_id and fixed_id not in used else None
            # An id that already owns a club goes only to the player of that name (a club made
            # before accounts.json existed); a new player never gets somebody else's club.
            try:
                claimed = {int(k): v for k, v in (self.claimed() or {}).items()}
            except (TypeError, ValueError):
                claimed = {}
            wanted = clean_name(name, '').lower()
            if new_id is None and wanted and not wanted.startswith('player'):
                for cid, cname in sorted(claimed.items()):
                    if cid not in used and (cname or '').lower() == wanted:
                        new_id = cid
                        break
            if new_id is None:
                new_id = 1000000001
                while new_id in used or new_id in claimed:
                    new_id += 1
            self.accounts[psn_id] = Account(new_id, psn_id, clean_name(name))
            self.save()
        return self.accounts[psn_id]

    def rename(self, account, name):
        clean = clean_name(name, '')
        if clean and clean != account.name:
            account.name = clean
            self.save()

    def issue_code(self, account, client_id):
        # Local private server: accept whatever OAuth client the game presents (UFC 3 uses its two
        # ids; fifa14 uses its own). The code/token stay bound to this id, so redeem stays consistent.
        if not client_id:
            raise ValueError('missing OAuth client id')
        now = time.monotonic()
        self.codes = {k: v for k, v in self.codes.items() if v[2] > now}
        code = 'UFC3CODE' + secrets.token_hex(16)
        self.codes[code] = (account, client_id, now + 300)
        return code

    def redeem_code(self, code, client_id, psn_id):
        # client_id / psn_id None means "do not check" (fifa14's Blaze login sends only the code,
        # issued for its own KETTLE server client, with no psn id in the request).
        record = self.codes.get(code)
        if (not record or record[2] <= time.monotonic()
                or (client_id is not None and record[1] != client_id)
                or (psn_id is not None and record[0].psn_id != psn_id)):
            raise ValueError('invalid or expired OAuth code')
        del self.codes[code]
        return record[0]

    def exchange_token(self, code, client_id, psn_id):
        account = self.redeem_code(code, client_id, psn_id)
        token = 'UFC3TOKEN' + secrets.token_hex(24)
        self.tokens[token] = (account, client_id, time.monotonic() + 86400)
        return token

    def token_account(self, token, psn_id):
        record = self.tokens.get(token)
        # psn_id None: the request does not say who it is (fifa14 token calls); the token decides.
        if not record or (psn_id is not None and record[0].psn_id != psn_id) or record[2] <= time.monotonic():
            raise ValueError('invalid or expired access token')
        return record[0], record[1]

    def login(self, request):
        def field(tag, kind, required=True):
            item = request.get(tag) if request else None
            if not item or item[0] != kind:
                if required:
                    raise ValueError('missing login field ' + tag)
                return None
            return item[1]
        # UFC 3 sends AUTH (the code) + EXTI (its psn id); fifa14 sends AUTH plus EXTI=0 (no psn id).
        # Redeem the code without binding it to a fixed client id, and treat EXTI 0 as "unset".
        account = self.redeem_code(field('AUTH', STRING), None, field('EXTI', INT, required=False) or None)
        # fifa14 puts the PSN online id (BB_USER_NAME) in EXTB: use it as the persona name.
        extb = field('EXTB', BLOB, required=False)
        if extb:
            self.rename(account, bytes(extb).split(b'\0', 1)[0].decode('ascii', 'ignore'))
        key = secrets.token_hex(32)
        now = int(time.time())
        persona = Struct(DSNM=(STRING, account.name), LAST=(INT, now), PID=(INT, account.id),
                         PLAT=(INT, PS4_PLATFORM), STAS=(INT, 1), XREF=(INT, account.psn_id))
        session = Struct({'1CON': (INT, 0), 'BUID': (INT, account.id), 'FRST': (INT, 0),
                          'GEO': (INT, 0), 'KEY': (STRING, key), 'LLOG': (INT, now),
                          'MAIL': (STRING, ''), 'PDTL': (STRUCT, persona), 'UID': (INT, account.id)})
        reply = encode_struct(Struct(ANON=(INT, 0), SESS=(STRUCT, session), SPAM=(INT, 0), UNDR=(INT, 0)))
        return account, key, reply


def user_authenticated(account, key):
    """UserSessions notification 8, UFC's UserSessionLoginInfo schema.

    BF4 demonstrates the reply + notification flow; UFC reflection uses 1CON
    instead of FRSC. CGID is the connection group (UserSessions 0x7802, entity type 2,
    the account id): GameManager tells the members of a game apart by it, and two
    clients with the default 0 both take themselves for the game's host.
    """
    now = int(time.time())
    return encode_struct([
        ('1CON', INT, 0), ('ALOC', INT, 1701729619), ('BUID', INT, account.id),
        ('CGID', OBJID, (0x7802, 2, account.id)), ('DSNM', STRING, account.name), ('FRST', INT, 0), ('KEY', STRING, key),
        ('LAST', INT, now), ('LLOG', INT, now), ('MAIL', STRING, ''),
        ('NASP', STRING, 'cem_ea_id'), ('PID', INT, account.id), ('PLAT', INT, PS4_PLATFORM),
        ('UID', INT, account.id), ('USTP', INT, 0), ('XREF', INT, account.psn_id),
    ])


def telemetry_config():
    return Struct(ADRS=(STRING, ''), ANON=(INT, 0), DISA=(STRING, 'ALL'),
                       FILT=(STRING, ''), LOC=(INT, 1701729619), NOOK=(STRING, ''),
                       PORT=(INT, 0), SDLY=(INT, 15000), SESS=(STRING, ''), SKEY=(STRING, ''),
                       SPCT=(INT, 0), STIM=(STRING, 'Default'))


def post_auth(account):
    """UFC PostAuthResponse contains TELE, TICK, UROP (no BF4 PSS).

    Ancillary telemetry/ticker services are disabled; no real EA endpoints are
    advertised. The local session is identified by the same Blaze UID.
    """
    ticker = Struct(ADRS=(STRING, ''), PORT=(INT, 0), SKEY=(STRING, ''))
    options = Struct(TMOP=(INT, 0), UID=(INT, account.id))
    return encode_struct(Struct(TELE=(STRUCT, telemetry_config()), TICK=(STRUCT, ticker), UROP=(STRUCT, options)))


def user_added(account, address=None):
    # UFC UserIdentification has nine fields. The EXID is the simulated PSN
    # account, while AID/ID/ORIG/PIDI refer to the local backend account/persona.
    user = Struct(AID=(INT, account.id), ALOC=(INT, 1701729619), EXBB=(BLOB, b''),
                  EXID=(INT, account.psn_id), ID=(INT, account.id), NAME=(STRING, account.name),
                  NASP=(STRING, 'cem_ea_id'), ORIG=(INT, account.id), PIDI=(INT, account.id))
    # The client supplies its network address later via updateNetworkInfo; do
    # not infer a reachable P2P address from the Blaze TCP connection's port.
    # ULST (Blaze3 UserSessionExtendedData, fifa14): the user's groups; its connection group
    # (0x7802, type 2, the account id) names it in GameManager mesh updates.
    data = Struct(ADDR=(UNION, address or Union()), QDAT=(STRUCT, Struct(DBPS=(INT, 0), NATT=(INT, 0), UBPS=(INT, 0))),
                  ULST=(LIST, (OBJID, [(0x7802, 2, account.id)])))
    return encode_struct(Struct(DATA=(STRUCT, data), USER=(STRUCT, user)))


def user_updated(account):
    return encode_struct(Struct(FLGS=(INT, 3), ID=(INT, account.id)))  # SUBSCRIBED | ONLINE
