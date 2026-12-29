"""fifa14 online: PSN presence, sessions and invitations kept by the online server.

The game copies used to share these through a folder (BB_PRESENCE_DIR), which only works on one PC
or a LAN share. Over the internet the runtime talks to this server instead (HTTP, the server's
port 80 -> 40080):

  GET  /bb/hello?id=<onlineId>&psn=<hex account id>   the player signs in: its server account
                                                       takes that PSN online id as its name
  GET  /bb/kv/<name>                                   a stored value (404 when there is none)
  PUT  /bb/kv/<name>                                   store a value (an empty body clears it)
  GET  /bb/friends?id=<onlineId>                       every other player, one per line:
                                                       <onlineId>\\t<psn account id>\\t<1 online|0>\\t<gameStatus>

The values are what the runtime wrote to files before: "<onlineId>.txt" (presence gameStatus),
"session-<sid>.data" / ".host" (PSN sessions), "invite-<onlineId>.txt" (a pending invitation).
Everything lives in memory: a restart of the server forgets it, as the games then sign in again.
"""
import time
import urllib.parse

MAX_VALUE = 64 * 1024
MAX_KEYS = 4096

_values = {}  # name -> (bytes, time stored)


def _answer(status, body=b'', content_type='text/plain; charset=utf-8'):
    reason = {200: 'OK', 204: 'No Content', 400: 'Bad Request', 404: 'Not Found', 413: 'Too Large'}.get(status, 'OK')
    return (f'HTTP/1.1 {status} {reason}\r\nContent-Type: {content_type}\r\nContent-Length: {len(body)}\r\n'
            'Connection: close\r\n\r\n').encode() + body


def _valid_key(name):
    return 0 < len(name) <= 128 and all(c.isalnum() or c in '-_.' for c in name) and '..' not in name


def _prune():
    if len(_values) <= MAX_KEYS:
        return
    for name, _ in sorted(_values.items(), key=lambda item: item[1][1])[:len(_values) - MAX_KEYS]:
        del _values[name]


def handles(target: bytes) -> bool:
    return target.startswith(b'/bb/')


def answer(request: bytes, identities, online, log) -> bytes:
    """The answer to one /bb/ HTTP request. `identities` is the server's IdentityStore, `online` its
    {blaze id: account} of connected games."""
    head, _, body = request.partition(b'\r\n\r\n')
    parts = head.split(b'\r\n', 1)[0].decode('latin-1').split(' ')
    if len(parts) < 2:
        return _answer(400)
    method, url = parts[0].upper(), urllib.parse.urlsplit(parts[1])
    query = dict(urllib.parse.parse_qsl(url.query))
    path = url.path

    if path == '/bb/hello':
        name, psn = query.get('id', ''), query.get('psn', '')
        try:
            psn_id = int(psn, 16)
            account = identities.account(psn_id, name)
        except ValueError:
            return _answer(400)
        if name and account.name != name:
            log(f'presence: account {account.id} {account.name} is now {name}')
        identities.rename(account, name)
        # a game that starts again has no pending invitation from its last run
        _values.pop(f'invite-{account.name}.txt', None)
        return _answer(200, str(account.id).encode())

    if path.startswith('/bb/kv/'):
        name = urllib.parse.unquote(path[len('/bb/kv/'):])
        if not _valid_key(name):
            return _answer(400)
        if method == 'GET':
            value = _values.get(name)
            return _answer(200, value[0], 'application/octet-stream') if value and value[0] else _answer(404)
        if method in ('PUT', 'POST'):
            if len(body) > MAX_VALUE:
                return _answer(413)
            if body:
                _values[name] = (body, time.time())
                _prune()
            else:
                _values.pop(name, None)
            if name.startswith('invite-'):
                log(f'presence: {name} {"set" if body else "cleared"}')
            return _answer(204)
        return _answer(400)

    if path == '/bb/friends':
        me = query.get('id', '')
        connected = {account.psn_id for account in online.values()}
        lines = []
        for account in sorted(identities.accounts.values(), key=lambda a: a.name.lower()):
            if account.name == me or account.name in ('', 'Player'):
                continue
            status = _values.get(f'{account.name}.txt', (b'', 0))[0].decode('utf-8', 'replace')
            status = status.replace('\t', ' ').replace('\n', ' ')[:300]
            lines.append(f'{account.name}\t{account.psn_id}\t{int(account.psn_id in connected)}\t{status}')
        return _answer(200, '\n'.join(lines).encode())

    return _answer(404)
