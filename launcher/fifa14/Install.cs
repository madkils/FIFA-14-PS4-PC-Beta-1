// FIFA 14 PC launcher: installing the game (or the update) into a folder the player picks.
// <pasta escolhida>\FIFA 14 PS4\jogo    the game (a dump folder copied, a PKG extracted, an ISO copied)
// <pasta escolhida>\FIFA 14 PS4\update  the optional update
// <pasta escolhida>\FIFA 14 PS4\FIFA 14.exe / FIFA 14 Launcher.exe  (atalho.exe + launcher.txt)
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace Fifa14Launcher
{
    static class Installer
    {
        public const string FolderName = "FIFA 14 PS4";

        public static string Target(string root, bool update) { return Path.Combine(root, update ? "update" : "jogo"); }

        /// Bytes the installed copy needs (0 when unknown).
        public static long SizeOf(string source)
        {
            try
            {
                if (Directory.Exists(source))
                    return new DirectoryInfo(source).EnumerateFiles("*", SearchOption.AllDirectories).Sum(f => f.Length);
                if (File.Exists(source)) return new FileInfo(source).Length;
            }
            catch { }
            return 0;
        }

        /// Copies or extracts source (folder, .pkg, .iso) into target. Throws with a message for the player.
        public static void Run(string source, string target, string dataDir, Action<string> progress)
        {
            if (Directory.Exists(target)) Directory.Delete(target, true);
            Directory.CreateDirectory(target);
            if (File.Exists(source) && Source.IsPkg(source))
            {
                progress("Extraindo o PKG para " + target + "...");
                Pkg.Extract(source, target, progress);
                return;
            }
            string err;
            string from = Source.Resolve(source, dataDir, out err, progress); // folder, or the mounted ISO
            if (from == null) throw new Exception(err);
            CopyTree(from, target, progress);
        }

        static void CopyTree(string from, string to, Action<string> progress)
        {
            var files = new DirectoryInfo(from).EnumerateFiles("*", SearchOption.AllDirectories).ToList();
            long total = Math.Max(1, files.Sum(f => f.Length)), done = 0;
            int lastPct = -1;
            var buf = new byte[4 << 20];
            foreach (var f in files)
            {
                string rel = f.FullName.Substring(from.TrimEnd('\\').Length).TrimStart('\\');
                string dst = Path.Combine(to, rel);
                Directory.CreateDirectory(Path.GetDirectoryName(dst));
                using (var i = f.OpenRead())
                using (var o = File.Create(dst))
                {
                    int n;
                    while ((n = i.Read(buf, 0, buf.Length)) > 0)
                    {
                        o.Write(buf, 0, n);
                        done += n;
                        int pct = (int)(done * 100 / total);
                        if (pct != lastPct)
                        {
                            lastPct = pct;
                            progress(string.Format("Instalando: {0}% ({1:0.0} de {2:0.0} GB)", pct, done / 1073741824.0, total / 1073741824.0));
                        }
                    }
                }
            }
        }

        /// "FIFA 14.exe" (game directly) and "FIFA 14 Launcher.exe" in root, pointing at the package.
        public static void MakeShortcuts(string root, string appDir)
        {
            string stub = new[] { Path.Combine(appDir, "launcher", "atalho.exe"), Path.Combine(appDir, "atalho.exe") }
                .FirstOrDefault(File.Exists);
            if (stub == null) throw new Exception("atalho.exe não está no pacote");
            File.Copy(stub, Path.Combine(root, "FIFA 14.exe"), true);
            File.Copy(stub, Path.Combine(root, "FIFA 14 Launcher.exe"), true);
            File.WriteAllText(Path.Combine(root, "launcher.txt"), appDir);
        }
    }
}
