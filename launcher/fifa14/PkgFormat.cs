// PS4 PKG extraction for fake-signed (backup) packages, the same steps as shadPS4 v.0.5.0
// (src/core/file_format/pkg.cpp, crypto.cpp; GPL-2.0-or-later), with .NET's own cryptography:
//
//   entry 0x10 ENTRY_KEYS: key #3 --RSA (PkgDerivedKey3Keyset)--> DK3
//   entry 0x20 IMAGE_KEY:  SHA-256(entry header || DK3) = IV|key; AES-128-CBC --> image key
//                          --RSA (FakeKeyset)--> EKPFS
//   HMAC-SHA256(EKPFS, 1 || seed at pfs_image+0x370) = tweak key | data key
//   the PFS image: AES-128-XTS, 0x1000-byte sectors; inside it a PFSC image: 0x10000-byte blocks,
//   zlib-compressed unless stored, holding the inode table and the directories.
//
// Console-encrypted (retail) packages use keys that only the console has: they are refused.
using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;

namespace Fifa14Launcher
{
    static partial class Pkg
    {
        const uint Magic = 0x7F434E54;
        const int Block = 0x10000, Sector = 0x1000, InodeSize = 0xA8;

        static uint BE32(byte[] b, int o) { return (uint)(b[o] << 24 | b[o + 1] << 16 | b[o + 2] << 8 | b[o + 3]); }
        static ulong BE64(byte[] b, int o) { return (ulong)BE32(b, o) << 32 | BE32(b, o + 4); }

        static byte[] ReadAt(Stream f, long off, int len)
        {
            var b = new byte[len];
            f.Seek(off, SeekOrigin.Begin);
            int got = 0;
            while (got < len) { int n = f.Read(b, got, len - got); if (n <= 0) throw new IOException("o PKG terminou antes do esperado (arquivo incompleto?)"); got += n; }
            return b;
        }

        static byte[] Strip(byte[] b)
        {
            int i = 0; while (i < b.Length - 1 && b[i] == 0) i++;
            var r = new byte[b.Length - i]; Array.Copy(b, i, r, 0, r.Length); return r;
        }

        static byte[] RsaDecrypt(byte[] cipher, bool derivedKey3)
        {
            var p = derivedKey3
                ? new RSAParameters { Modulus = PkgKeys.PkgDerivedKey3Keyset_Modulus, Exponent = Strip(PkgKeys.PkgDerivedKey3Keyset_PublicExponent),
                    D = PkgKeys.PkgDerivedKey3Keyset_PrivateExponent, P = PkgKeys.PkgDerivedKey3Keyset_Prime1, Q = PkgKeys.PkgDerivedKey3Keyset_Prime2,
                    DP = PkgKeys.PkgDerivedKey3Keyset_Exponent1, DQ = PkgKeys.PkgDerivedKey3Keyset_Exponent2, InverseQ = PkgKeys.PkgDerivedKey3Keyset_Coefficient }
                : new RSAParameters { Modulus = PkgKeys.FakeKeyset_Modulus, Exponent = Strip(PkgKeys.FakeKeyset_PublicExponent),
                    D = PkgKeys.FakeKeyset_PrivateExponent, P = PkgKeys.FakeKeyset_Prime1, Q = PkgKeys.FakeKeyset_Prime2,
                    DP = PkgKeys.FakeKeyset_Exponent1, DQ = PkgKeys.FakeKeyset_Exponent2, InverseQ = PkgKeys.FakeKeyset_Coefficient };
            using (var rsa = new RSACryptoServiceProvider())
            {
                rsa.ImportParameters(p);
                try { return rsa.Decrypt(cipher, false); } // PKCS#1 v1.5
                catch (CryptographicException)
                {
                    throw new InvalidDataException("PKG criptografado pelo console (não é um PKG de backup/fake): não dá para extrair no PC");
                }
            }
        }

        class Reader : IDisposable
        {
            readonly FileStream f;
            readonly long pfsOffset;
            readonly ICryptoTransform dataDec, tweakEnc;
            public long PfscOffset;
            public ulong[] Map;
            public Reader(string path, long pfsOffset, byte[] dataKey, byte[] tweakKey)
            {
                f = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20);
                this.pfsOffset = pfsOffset;
                var aes = new AesManaged { Mode = CipherMode.ECB, Padding = PaddingMode.None, KeySize = 128 };
                dataDec = aes.CreateDecryptor(dataKey, new byte[16]);
                tweakEnc = aes.CreateEncryptor(tweakKey, new byte[16]);
            }
            public void Dispose() { f.Dispose(); dataDec.Dispose(); tweakEnc.Dispose(); }

            /// Plain bytes [off, off+len) of the PFS image (AES-XTS by 0x1000-byte sector).
            public byte[] Outer(long off, int len)
            {
                long first = off / Sector, last = (off + len + Sector - 1) / Sector;
                int n = (int)(last - first) * Sector;
                var buf = ReadAt(f, pfsOffset + first * Sector, n);
                var tweaks = new byte[n];
                var t = new byte[16];
                for (long s = 0; s < last - first; s++)
                {
                    var plainTweak = new byte[16];
                    BitConverter.GetBytes((ulong)(first + s)).CopyTo(plainTweak, 0);
                    tweakEnc.TransformBlock(plainTweak, 0, 16, t, 0);
                    for (int b = 0; b < Sector / 16; b++)
                    {
                        Buffer.BlockCopy(t, 0, tweaks, (int)(s * Sector) + b * 16, 16);
                        // t *= x in GF(2^128), little-endian (XTS)
                        int carry = 0;
                        for (int k = 0; k < 16; k++) { int v = t[k] << 1 | carry; carry = v >> 8; t[k] = (byte)v; }
                        if (carry != 0) t[0] ^= 0x87;
                    }
                }
                for (int i = 0; i < n; i++) buf[i] ^= tweaks[i];
                dataDec.TransformBlock(buf, 0, n, buf, 0);
                for (int i = 0; i < n; i++) buf[i] ^= tweaks[i];
                var r = new byte[len];
                Buffer.BlockCopy(buf, (int)(off - first * Sector), r, 0, len);
                return r;
            }

            /// One 0x10000-byte block of the PFSC image, inflated.
            public byte[] PfscBlock(long i)
            {
                long so = (long)Map[i], size = (long)Map[i + 1] - so;
                var raw = Outer(PfscOffset + so, (int)size);
                if (size >= Block) return raw;
                var outp = new byte[Block];
                // zlib stream: skip its 2-byte header for DeflateStream
                using (var z = new DeflateStream(new MemoryStream(raw, 2, raw.Length - 2), CompressionMode.Decompress))
                {
                    int got = 0, n;
                    while (got < Block && (n = z.Read(outp, got, Block - got)) > 0) got += n;
                }
                return outp;
            }
        }

        struct Node { public ushort Mode; public long Size; public uint Blocks, Loc; }

        public static void Extract(string pkgPath, string outDir, Action<string> progress)
        {
            byte[] h;
            var entries = new List<byte[]>();
            byte[] dk3 = null, ekpfs = null, seed;
            long pfsOffset;
            Directory.CreateDirectory(outDir);
            using (var f = new FileStream(pkgPath, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                h = ReadAt(f, 0, 0x1000);
                if (BE32(h, 0) != Magic) throw new InvalidDataException("não é um PKG de PS4");
                int count = (int)BE32(h, 0x10);
                long table = BE32(h, 0x18);
                pfsOffset = (long)BE64(h, 0x410);
                var tbl = ReadAt(f, table, count * 32);
                for (int i = 0; i < count; i++)
                {
                    var e = new byte[32]; Buffer.BlockCopy(tbl, i * 32, e, 0, 32);
                    entries.Add(e);
                    uint id = BE32(e, 0), flags1 = BE32(e, 8), off = BE32(e, 16), size = BE32(e, 20);
                    if (id == 0x10)
                    {
                        var keys = ReadAt(f, off, 32 + 7 * 32 + 7 * 256);
                        var key3 = new byte[256]; Buffer.BlockCopy(keys, 32 + 7 * 32 + 3 * 256, key3, 0, 256);
                        dk3 = RsaDecrypt(key3, true);
                    }
                    else if (id == 0x20)
                    {
                        if (dk3 == null) throw new InvalidDataException("PKG sem ENTRY_KEYS antes de IMAGE_KEY");
                        var img = ReadAt(f, off, 256);
                        var concat = new byte[64]; Buffer.BlockCopy(e, 0, concat, 0, 32); Buffer.BlockCopy(dk3, 0, concat, 32, Math.Min(32, dk3.Length));
                        byte[] ivKey; using (var sha = SHA256.Create()) ivKey = sha.ComputeHash(concat);
                        var key = new byte[16]; var iv = new byte[16];
                        Buffer.BlockCopy(ivKey, 16, key, 0, 16); Buffer.BlockCopy(ivKey, 0, iv, 0, 16);
                        byte[] imgKey;
                        using (var aes = new AesManaged { Mode = CipherMode.CBC, Padding = PaddingMode.None, KeySize = 128 })
                        using (var dec = aes.CreateDecryptor(key, iv)) imgKey = dec.TransformFinalBlock(img, 0, 256);
                        ekpfs = RsaDecrypt(imgKey, false);
                    }
                    else
                    {
                        // the package's own sce_sys files that are not encrypted (param.sfo, pictures)
                        string name = EntryName(id);
                        if (name != null && (flags1 & 0x80000000) == 0 && size > 0 && size < 64 << 20)
                        {
                            string dst = Path.Combine(outDir, "sce_sys", name.Replace('/', Path.DirectorySeparatorChar));
                            Directory.CreateDirectory(Path.GetDirectoryName(dst));
                            File.WriteAllBytes(dst, ReadAt(f, off, (int)size));
                        }
                    }
                }
                if (ekpfs == null) throw new InvalidDataException("PKG sem chave da imagem (IMAGE_KEY)");
                seed = ReadAt(f, pfsOffset + 0x370, 16);
            }
            byte[] tweakKey = new byte[16], dataKey = new byte[16];
            using (var hmac = new HMACSHA256(Sub(ekpfs, 0, 32)))
            {
                var d = new byte[20]; BitConverter.GetBytes(1u).CopyTo(d, 0); Buffer.BlockCopy(seed, 0, d, 4, 16);
                var k = hmac.ComputeHash(d);
                Buffer.BlockCopy(k, 0, tweakKey, 0, 16); Buffer.BlockCopy(k, 16, dataKey, 0, 16);
            }
            long pfsSize = (long)BE64(h, 0x418);
            using (var r = new Reader(pkgPath, pfsOffset, dataKey, tweakKey))
            {
                // the PFSC image inside the PFS image
                r.PfscOffset = -1;
                for (long i = 0x20000; i < pfsSize; i += Block)
                    if (BitConverter.ToUInt32(r.Outer(i, 16), 0) == 0x43534650) { r.PfscOffset = i; break; }
                if (r.PfscOffset < 0) throw new InvalidDataException("PFSC não encontrado (PKG criptografado pelo console ou danificado)");
                var ph = r.Outer(r.PfscOffset, 0x30);
                long blockSz2 = BitConverter.ToInt64(ph, 0x10), blockOffsets = BitConverter.ToInt64(ph, 0x18), dataLength = BitConverter.ToInt64(ph, 0x28);
                if (blockSz2 != Block) throw new InvalidDataException("bloco PFSC inesperado: " + blockSz2);
                long numBlocks = dataLength / blockSz2;
                var mapBytes = r.Outer(r.PfscOffset + blockOffsets, (int)(numBlocks + 1) * 8);
                r.Map = new ulong[numBlocks + 1];
                for (long i = 0; i <= numBlocks; i++) r.Map[i] = BitConverter.ToUInt64(mapBytes, (int)i * 8);

                // inodes, then the directories (the same walk as shadPS4)
                var b0 = r.PfscBlock(0);
                uint ndinode = BitConverter.ToUInt32(b0, 0x30);
                long occupied = ((long)ndinode * InodeSize + Block - 1) / Block;
                var nodes = new List<Node>();
                for (long i = 1; i <= occupied && i < numBlocks; i++)
                {
                    var b = r.PfscBlock(i);
                    for (int p = 0; p + InodeSize <= Block; p += InodeSize)
                    {
                        ushort mode = BitConverter.ToUInt16(b, p);
                        if (mode == 0) break;
                        nodes.Add(new Node { Mode = mode, Size = BitConverter.ToInt64(b, p + 8), Blocks = BitConverter.ToUInt32(b, p + 0x60), Loc = BitConverter.ToUInt32(b, p + 0x64) });
                    }
                }
                var paths = new Dictionary<int, string>();
                var files = new List<int>();
                string current = outDir;
                bool dirsReached = false;
                int counter = 0;
                for (long i = occupied + 1; i < numBlocks; i++)
                {
                    var b = r.PfscBlock(i);
                    if (Encoding.ASCII.GetString(b, 0x10, 15) == "flat_path_table")
                    {
                        // the super-root: its "uroot" entry is the game's root folder
                        int count = 0;
                        for (int p = 0; p + 16 <= Block; )
                        {
                            int ino = BitConverter.ToInt32(b, p), nlen = BitConverter.ToInt32(b, p + 8), ent = BitConverter.ToInt32(b, p + 12);
                            if (ino == 0 || ent <= 0) break;
                            count++;
                            if (Encoding.UTF8.GetString(b, p + 16, Math.Min(nlen, Block - p - 16)) == "uroot") { paths[ino] = outDir; count = -1000; }
                            p += ent;
                        }
                        if (count > 0) paths[count] = outDir;
                        continue;
                    }
                    if (!dirsReached && b[0x10] == '.' && b[0x28] == '.' && b[0x29] == '.') dirsReached = true;
                    if (!dirsReached) continue;
                    bool end = false;
                    for (int p = 0; p + 16 <= Block; )
                    {
                        int ino = BitConverter.ToInt32(b, p), type = BitConverter.ToInt32(b, p + 4), nlen = BitConverter.ToInt32(b, p + 8), ent = BitConverter.ToInt32(b, p + 12);
                        if (ino == 0 || ent <= 0) break;
                        string name = Encoding.UTF8.GetString(b, p + 16, Math.Max(0, Math.Min(nlen, Block - p - 16)));
                        p += ent;
                        if (type == 4) { string cd; if (paths.TryGetValue(ino, out cd)) current = cd; continue; }
                        if (type == 5) continue;
                        if (name.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || name == ".." || name == ".") continue;
                        string full = Path.Combine(current, name);
                        paths[ino] = full;
                        if (type == 3) Directory.CreateDirectory(full);
                        else if (type == 2) files.Add(ino);
                        counter++;
                        if (counter + 1 >= ndinode) { end = true; break; }
                    }
                    if (end) break;
                }
                if (files.Count == 0) throw new InvalidDataException("nenhum arquivo encontrado dentro do PKG");

                // the files
                long total = 0, done = 0;
                foreach (int ino in files) if (ino < nodes.Count) total += nodes[ino].Size;
                int last = -1;
                foreach (int ino in files)
                {
                    if (ino >= nodes.Count) continue;
                    var n = nodes[ino];
                    string dst = paths[ino];
                    Directory.CreateDirectory(Path.GetDirectoryName(dst));
                    using (var o = new FileStream(dst, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20))
                    {
                        long left = n.Size;
                        for (uint j = 0; j < n.Blocks && left > 0; j++)
                        {
                            var b = r.PfscBlock(n.Loc + j);
                            int w = (int)Math.Min(left, Block);
                            o.Write(b, 0, w);
                            left -= w; done += w;
                            int pct = total > 0 ? (int)(done * 100 / total) : 100;
                            if (pct != last && progress != null) { last = pct; progress("Extraindo o PKG (só na primeira vez): " + pct + "%"); }
                        }
                    }
                }
            }
        }

        /// FIFA14.exe --selftest-pkg: the keysets decrypt what their public halves encrypt, and
        /// the XTS sector decryption matches the IEEE 1619 test vectors 1 and 2.
        public static int SelfTest(TextWriter w)
        {
            int bad = 0;
            foreach (bool derived in new[] { false, true })
            {
                var p = new RSAParameters
                {
                    Modulus = derived ? PkgKeys.PkgDerivedKey3Keyset_Modulus : PkgKeys.FakeKeyset_Modulus,
                    Exponent = Strip(derived ? PkgKeys.PkgDerivedKey3Keyset_PublicExponent : PkgKeys.FakeKeyset_PublicExponent)
                };
                var secret = new byte[32]; for (int i = 0; i < 32; i++) secret[i] = (byte)(i * 7 + 1);
                byte[] cipher;
                using (var rsa = new RSACryptoServiceProvider()) { rsa.ImportParameters(p); cipher = rsa.Encrypt(secret, false); }
                bool ok = Convert.ToBase64String(RsaDecrypt(cipher, derived)) == Convert.ToBase64String(secret);
                w.WriteLine("RSA " + (derived ? "PkgDerivedKey3Keyset" : "FakeKeyset") + ": " + (ok ? "OK" : "FALHOU")); if (!ok) bad++;
            }
            var vectors = new[]
            {
                new { Key1 = (byte)0, Key2 = (byte)0, Sector = 0L, Plain = (byte)0, Cipher = "917cf69ebd68b2ec9b9fe9a3eadda692cd43d2f59598ed858c02c2652fbf922e" },
                new { Key1 = (byte)0x11, Key2 = (byte)0x22, Sector = 0x3333333333L, Plain = (byte)0x44, Cipher = "c454185e6a16936e39334038acef838bfb186fff7480adc4289382ecd6d394f0" },
            };
            foreach (var v in vectors)
            {
                string file = Path.Combine(Path.GetTempPath(), "fifa14-xts-test.bin");
                var buf = new byte[Sector];
                for (int i = 0; i < 32; i++) buf[i] = Convert.ToByte(v.Cipher.Substring(i * 2, 2), 16);
                File.WriteAllBytes(file, buf);
                var k1 = new byte[16]; var k2 = new byte[16];
                for (int i = 0; i < 16; i++) { k1[i] = v.Key1; k2[i] = v.Key2; }
                byte[] plain;
                using (var r = new Reader(file, -v.Sector * Sector, k1, k2)) plain = r.Outer(v.Sector * Sector, 32);
                bool ok = true; foreach (var b in plain) ok &= b == v.Plain;
                w.WriteLine("XTS IEEE 1619 setor " + v.Sector.ToString("x") + ": " + (ok ? "OK" : "FALHOU " + BitConverter.ToString(plain)));
                if (!ok) bad++;
                File.Delete(file);
            }
            return bad;
        }

        static byte[] Sub(byte[] b, int o, int n) { var r = new byte[Math.Min(n, b.Length - o)]; Buffer.BlockCopy(b, o, r, 0, r.Length); return r; }

        // the package's own sce_sys files (pkg_type.cpp of shadPS4)
        static string EntryName(uint id)
        {
            switch (id)
            {
                case 0x1000: return "param.sfo";
                case 0x1006: return "pic1.png";
                case 0x1200: return "icon0.png";
                case 0x1220: return "pic0.png";
                case 0x1260: return "changeinfo/changeinfo.xml";
                default: return null;
            }
        }
    }
}
