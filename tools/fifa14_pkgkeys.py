# SPDX-License-Identifier: GPL-2.0-or-later
"""Gera launcher/fifa14/PkgKeys.cs (abrir PKG) a partir do keys.h público do shadPS4 v.0.5.0. As chaves não ficam neste repositório.
    python tools/fifa14_pkgkeys.py"""
import hashlib, re, urllib.request
from pathlib import Path
URL = 'https://raw.githubusercontent.com/shadps4-emu/shadPS4/v.0.5.0/src/core/crypto/keys.h'
SHA = '44a738064e208e0349f161afe58bf13e1a8ab7653f09f6f7fd370c9ee6417e2b'
OUT = Path(__file__).resolve().parent.parent / 'launcher' / 'fifa14' / 'PkgKeys.cs'
b = urllib.request.urlopen(URL, timeout=60).read()
if hashlib.sha256(b).hexdigest() != SHA: raise SystemExit('keys.h: SHA-256 diferente')
o = ['// Generated from shadPS4 v.0.5.0 src/core/crypto/keys.h (GPL-2.0-or-later): the public', '// RSA keysets of fake-signed (backup) PS4 packages. Big-endian byte arrays.', 'namespace Fifa14Launcher', '{', '    static class PkgKeys', '    {']
for cls, body in re.findall(r'class (\w+) \{(.*?)\n\};', b.decode(), re.S):
    if cls not in ('FakeKeyset', 'PkgDerivedKey3Keyset'): continue
    for name, vals in re.findall(r'CryptoPP::byte (\w+)\[\] = \{(.*?)\}', body, re.S):
        v = [int(x, 0) for x in re.findall(r'0x[0-9A-Fa-f]+|\d+', vals)]
        o.append('        public static readonly byte[] %s_%s = {  // %d bytes' % (cls, name, len(v)))
        o += ['            ' + ' '.join('0x%02X,' % x for x in v[i:i + 16]) for i in range(0, len(v), 16)] + ['        };']
OUT.write_text('\n'.join(o + ['    }', '}', '']), encoding='utf-8', newline='\n'); print('PkgKeys.cs gerado')
