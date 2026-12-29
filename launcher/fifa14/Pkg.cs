// PS4 backup PKG (fake-signed) extraction: filled in below.
using System;
using System.IO;

namespace Fifa14Launcher
{
    static partial class Pkg
    {
        /// The extracted folder of a PKG (extracted once into cacheDir\<name>), or null with err.
        public static string ExtractCached(string pkg, string cacheDir, out string err, Action<string> progress)
        {
            err = null;
            string name = Path.GetFileNameWithoutExtension(pkg);
            string outDir = Path.Combine(cacheDir, name);
            string stamp = Path.Combine(outDir, ".fifa14-pkg-done");
            var info = new FileInfo(pkg);
            string want = info.Length + "|" + info.LastWriteTimeUtc.Ticks;
            if (File.Exists(stamp) && File.ReadAllText(stamp) == want) return outDir;
            try
            {
                if (Directory.Exists(outDir)) Directory.Delete(outDir, true);
                Extract(pkg, outDir, progress);
                File.WriteAllText(stamp, want);
                return outDir;
            }
            catch (Exception e)
            {
                err = "PKG: " + e.Message;
                return null;
            }
        }

        public static int ExtractCli(string pkg, string outDir)
        {
            try
            {
                Extract(pkg, outDir, msg => Console.WriteLine(msg));
                Console.WriteLine("ok");
                return 0;
            }
            catch (Exception e)
            {
                Console.WriteLine("ERRO: " + e);
                return 1;
            }
        }
    }
}
