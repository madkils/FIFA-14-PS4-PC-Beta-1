// FIFA 14 PC launcher: updates of the port itself, from the project's GitHub Releases.
//
// atualizacao.txt (next to FIFA14.exe) names the repository: "repo=owner/name". Without it
// nothing is checked. RELEASE.txt holds the installed release name (the package script writes it,
// e.g. "Beta2"); a release is newer when its tag's number is higher ("Beta3" > "Beta2").
// The release's asset FIFA14-PC-<tag>.zip (+ optional .zip.sha256) is downloaded into
// dados\atualizacao, checked, unpacked, and a small batch file copies it over the package after
// the launcher exits (dados, mods and fifa14-launcher.ini are never touched), then reopens it.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

namespace Fifa14Launcher
{
    class UpdateInfo
    {
        public string Tag, Notes, ZipUrl, ShaUrl, ZipName;
    }

    static class Updater
    {
        const string Agent = "FIFA14-PC-Launcher";

        public static string Repo(string appDir)
        {
            string f = Path.Combine(appDir, "atualizacao.txt");
            if (!File.Exists(f)) return null;
            foreach (var line in File.ReadAllLines(f))
            {
                var m = Regex.Match(line.Trim(), @"^repo\s*=\s*([\w.-]+/[\w.-]+)$");
                if (m.Success) return m.Groups[1].Value;
            }
            return null;
        }

        public static string Installed(string appDir)
        {
            string f = Path.Combine(appDir, "RELEASE.txt");
            return File.Exists(f) ? File.ReadAllText(f).Trim() : "";
        }

        static long Number(string tag)
        {
            var m = Regex.Matches(tag ?? "", @"\d+");
            long n = 0;
            foreach (Match x in m) n = n * 1000 + long.Parse(x.Value);  // "1.2.3" -> 1002003, "Beta2" -> 2
            return n;
        }

        static WebClient Client()
        {
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; // TLS 1.2
            var wc = new WebClient();
            wc.Headers[HttpRequestHeader.UserAgent] = Agent;
            return wc;
        }

        /// <summary>The newest release when it is newer than the installed one, else null.</summary>
        public static UpdateInfo Check(string appDir)
        {
            string repo = Repo(appDir);
            if (repo == null) return null;
            string installed = Installed(appDir);
            if (installed == "") return null; // a development build (no RELEASE.txt): never replaced
            string json;
            using (var wc = Client())
            {
                wc.Headers[HttpRequestHeader.Accept] = "application/vnd.github+json";
                // the list, not /releases/latest: that one skips pre-releases (the betas are)
                json = wc.DownloadString("https://api.github.com/repos/" + repo + "/releases?per_page=20");
            }
            var list = new JavaScriptSerializer().Deserialize<List<Dictionary<string, object>>>(json);
            Dictionary<string, object> rel = null;
            foreach (var r in list)
            {
                if (r.ContainsKey("draft") && r["draft"] is bool && (bool)r["draft"]) continue;
                string t = r.ContainsKey("tag_name") ? r["tag_name"] as string : null;
                if (t != null && (rel == null || Number(t) > Number(rel["tag_name"] as string))) rel = r;
            }
            if (rel == null) return null;
            string tag = rel["tag_name"] as string;
            if (Number(tag) <= Number(installed)) return null;
            var info = new UpdateInfo { Tag = tag, Notes = rel.ContainsKey("body") ? (rel["body"] as string ?? "") : "" };
            var assets = rel.ContainsKey("assets") ? rel["assets"] as System.Collections.ArrayList : null;
            if (assets != null)
                foreach (Dictionary<string, object> a in assets)
                {
                    string name = a["name"] as string, url = a["browser_download_url"] as string;
                    if (name == null || url == null) continue;
                    if (name.EndsWith(".zip", StringComparison.OrdinalIgnoreCase) && name.StartsWith("FIFA14-PC", StringComparison.OrdinalIgnoreCase))
                    { info.ZipUrl = url; info.ZipName = name; }
                    else if (name.EndsWith(".zip.sha256", StringComparison.OrdinalIgnoreCase)) info.ShaUrl = url;
                }
            return info.ZipUrl == null ? null : info;
        }

        /// <summary>Downloads, checks and unpacks; returns the folder holding the new package.</summary>
        public static string Download(string appDir, UpdateInfo u, Action<string> progress)
        {
            string work = Path.Combine(appDir, "dados", "atualizacao");
            if (Directory.Exists(work)) Directory.Delete(work, true);
            Directory.CreateDirectory(work);
            string zip = Path.Combine(work, u.ZipName);
            using (var wc = Client())
            {
                wc.DownloadProgressChanged += (s, e) =>
                    progress(string.Format("Baixando {0}: {1}% ({2} de {3} MB)", u.Tag, e.ProgressPercentage,
                                           e.BytesReceived >> 20, Math.Max(1, e.TotalBytesToReceive >> 20)));
                var t = wc.DownloadFileTaskAsync(new Uri(u.ZipUrl), zip);
                t.Wait();
                if (u.ShaUrl != null)
                {
                    progress("Conferindo o arquivo baixado...");
                    string expected = wc.DownloadString(u.ShaUrl).Trim().Split(' ', '\t')[0].ToLowerInvariant();
                    string got;
                    using (var sha = SHA256.Create()) using (var fs = File.OpenRead(zip))
                        got = BitConverter.ToString(sha.ComputeHash(fs)).Replace("-", "").ToLowerInvariant();
                    if (got != expected) throw new Exception("o arquivo baixado está corrompido (sha256 não confere); tente de novo");
                }
            }
            progress("Descompactando...");
            string unpacked = Path.Combine(work, "novo");
            ZipFile.ExtractToDirectory(zip, unpacked);
            // the zip holds one folder (FIFA14-PC-<tag>) with the package inside
            var dirs = Directory.GetDirectories(unpacked);
            string root = dirs.Length == 1 && Directory.GetFiles(unpacked).Length == 0 ? dirs[0] : unpacked;
            if (!File.Exists(Path.Combine(root, "FIFA14.exe"))) throw new Exception("o pacote baixado não tem o FIFA14.exe");
            return root;
        }

        /// <summary>Starts the copy (after this process exits) and the new launcher.</summary>
        public static void ApplyAfterExit(string appDir, string newRoot)
        {
            int pid = Process.GetCurrentProcess().Id;
            string bat = Path.Combine(appDir, "dados", "atualizacao", "aplicar.cmd");
            var sb = new StringBuilder();
            sb.AppendLine("@echo off");
            sb.AppendLine("chcp 65001 >nul");
            sb.AppendLine(":espera");
            sb.AppendLine("tasklist /FI \"PID eq " + pid + "\" 2>nul | find \"" + pid + "\" >nul && (timeout /t 1 /nobreak >nul & goto espera)");
            sb.AppendLine("robocopy \"" + newRoot + "\" \"" + appDir.TrimEnd('\\') + "\" /E /R:5 /W:1 /XD dados mods /XF fifa14-launcher.ini >nul");
            sb.AppendLine("start \"\" \"" + Path.Combine(appDir, "FIFA14.exe") + "\"");
            File.WriteAllText(bat, sb.ToString(), new UTF8Encoding(false));
            Process.Start(new ProcessStartInfo("cmd.exe", "/c \"" + bat + "\"")
            { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Path.GetTempPath() });
        }
    }
}
