// FIFA 14 PC: the two small programs the launcher puts in the folder where the game is installed.
//   "FIFA 14.exe"          -> opens the game directly (FIFA14.exe --jogar: saved options, no menu)
//   "FIFA 14 Launcher.exe" -> opens the launcher
// Both are this same program; the name decides. launcher.txt next to it holds the folder of the
// port package (where FIFA14.exe is). Built by build.cmd as atalho.exe.
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

static class Atalho
{
    [STAThread]
    static void Main()
    {
        string self = Application.ExecutablePath;
        string dir = Path.GetDirectoryName(self);
        string cfg = Path.Combine(dir, "launcher.txt");
        string pkg = File.Exists(cfg) ? File.ReadAllText(cfg).Trim() : "";
        string exe = Path.Combine(pkg, "FIFA14.exe");
        if (pkg == "" || !File.Exists(exe))
        {
            MessageBox.Show("Não encontrei o FIFA14.exe do port em:\r\n" + (pkg == "" ? "(launcher.txt vazio)" : pkg) +
                            "\r\n\r\nAbra o launcher do port e escolha o jogo de novo para recriar este atalho.",
                            "FIFA 14 PC", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return;
        }
        bool launcher = Path.GetFileNameWithoutExtension(self).IndexOf("launcher", StringComparison.OrdinalIgnoreCase) >= 0;
        Process.Start(new ProcessStartInfo(exe, launcher ? "" : "--jogar") { WorkingDirectory = pkg, UseShellExecute = false });
    }
}
