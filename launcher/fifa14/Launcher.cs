// FIFA 14 PC (Beta) launcher: one window drawn like the game's own menus.
// Built with the C# 5 compiler that ships with Windows (launcher/fifa14/build.cmd); no runtime to
// install. It picks the game (a dump folder, a backup PKG or an ISO) and the optional update,
// shows the game's own pictures (sce_sys and the World Cup's menu tiles, read from the user's
// copy at run time: no game file is part of the package), keeps the options in
// fifa14-launcher.ini and starts python\python.exe scripts\fifa14_run.py.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace Fifa14Launcher
{
    static class Program
    {
        [DllImport("user32.dll")] static extern bool SetProcessDPIAware();

        [STAThread]
        static void Main(string[] args)
        {
            try { SetProcessDPIAware(); } catch { }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            if (args.Length >= 1 && args[0] == "--selftest-pkg")
            {
                int bad;
                using (var w = new StreamWriter(Path.Combine(Path.GetTempPath(), "fifa14-selftest.txt")))
                    bad = Pkg.SelfTest(w);
                Environment.Exit(bad);
            }
            if (args.Length >= 2 && args[0] == "--resolve")
            {
                // test hook: where a game path (folder, ISO, PKG) ends up, written to %TEMP%
                string err;
                string root = Source.Resolve(args[1], Path.Combine(Path.GetDirectoryName(Application.ExecutablePath), "dados"), out err, null);
                File.WriteAllText(Path.Combine(Path.GetTempPath(), "fifa14-resolve.txt"), (root ?? "null") + "|" + (err ?? ""));
                Environment.Exit(root == null ? 1 : 0);
            }
            if (args.Length >= 3 && args[0] == "--extract-pkg")
            {
                // test hook: FIFA14.exe --extract-pkg <pkg> <out folder>
                Environment.Exit(Pkg.ExtractCli(args[1], args[2]));
            }
            if (args.Length >= 3 && args[0] == "--install")
            {
                // test hook: FIFA14.exe --install <source> <chosen folder> [update]
                string appDir = Path.GetDirectoryName(Application.ExecutablePath);
                string root = Path.Combine(args[2], Installer.FolderName);
                string log = Path.Combine(Path.GetTempPath(), "fifa14-install.txt");
                try
                {
                    Installer.Run(args[1], Installer.Target(root, args.Length > 3), Path.Combine(appDir, "dados"), m => { });
                    Installer.MakeShortcuts(root, appDir);
                    File.WriteAllText(log, "ok|" + root);
                    Environment.Exit(0);
                }
                catch (Exception e) { File.WriteAllText(log, "erro|" + e.Message); Environment.Exit(1); }
            }
            // "FIFA 14.exe" in the install folder: straight into the game with the saved options
            Application.Run(new LauncherForm(args.Length >= 1 && args[0] == "--jogar"));
        }
    }

    // ---- options (fifa14-launcher.ini: key=value, kept in order, unknown keys kept) ----------
    class Ini
    {
        readonly string path;
        readonly List<KeyValuePair<string, string>> items = new List<KeyValuePair<string, string>>();
        public Ini(string path) { this.path = path; Load(); }
        public void Load()
        {
            items.Clear();
            if (!File.Exists(path)) return;
            foreach (var raw in File.ReadAllLines(path, Encoding.UTF8))
            {
                int eq = raw.IndexOf('=');
                if (eq <= 0) continue;
                items.Add(new KeyValuePair<string, string>(raw.Substring(0, eq).Trim(), raw.Substring(eq + 1).Trim()));
            }
        }
        public string Get(string key, string def)
        {
            foreach (var kv in items) if (kv.Key == key) return kv.Value;
            return def;
        }
        public void Set(string key, string value)
        {
            for (int i = 0; i < items.Count; i++)
                if (items[i].Key == key) { items[i] = new KeyValuePair<string, string>(key, value); return; }
            items.Add(new KeyValuePair<string, string>(key, value));
        }
        public void Save()
        {
            try { File.WriteAllLines(path, items.Select(kv => kv.Key + "=" + kv.Value).ToArray(), new UTF8Encoding(false)); }
            catch { }
        }
    }

    // ---- one choice setting (a row with ◀ value ▶) --------------------------------------------
    class Choice
    {
        public string Key, Title, Hint;
        public string[] Values, Labels;
        public int Index;
        public Action Run;   // an action row (Enter, ◀ ▶ or a click run it) instead of a value
        public Choice(string key, string title, string hint, string[] values, string[] labels)
        { Key = key; Title = title; Hint = hint; Values = values; Labels = labels; }
        public string Value { get { return Values[Index]; } }
        public string Label { get { return Labels[Index]; } }
        public void Load(Ini ini, string def)
        {
            string v = ini.Get(Key, def);
            Index = Math.Max(0, Array.IndexOf(Values, v));
        }
    }

    // ---- clickable areas of the current frame -------------------------------------------------
    class Hot
    {
        public RectangleF Rect; public Action Click; public int Focus = -1; public string Tip;
    }

    class LauncherForm : Form
    {
        // logical canvas 1280x720, scaled to the screen
        const float W = 1280, H = 720;
        float scale = 1f;
        readonly string appDir, dataDir, pythonExe, iniPath, artDir;
        readonly Ini ini;
        readonly List<Hot> hots = new List<Hot>();
        int tab;           // 0 início, 1 jogo, 2 gráficos, 3 partida, 4 mods, 5 online
        const int TabCount = 8;
        int focus;         // focused row/tile of the tab (keyboard)
        int hover = -1;    // hovered hot index
        string status = "", statusDetail = "";
        bool statusError;
        Process gameProcess;
        bool busy;

        // game source state
        string gamePath = "", updatePath = "";
        bool useUpdate = true;
        string gameInfo = "Nenhum jogo selecionado", updateInfo = "Nenhum update (opcional)";
        bool gameOk, updateOk, updateHasWorldCup;
        readonly List<string> problems = new List<string>();

        // art
        readonly object artLock = new object();
        Image artBackground, artBackgroundWc, artPic0, artWcBanner, artWcKickoff, artWcChallenges;

        readonly Choice tela, janela, render, aa, fps, vsync, estadio, bola, modsSwitch;
        readonly List<Choice> graphics, match;
        // aba ONLINE: amistosos e Ultimate Team pelo servidor de quem hospeda
        readonly Choice onlineSwitch, onlineName, onlineServer, onlineHost, infiniteCoins;
        readonly List<Choice> onlineRows;
        // aba CONTROLES: teclas do teclado (Teclado.cs, gravadas no bbport.ini do pacote)
        readonly Choice keysEdit, keysReset;
        readonly List<Choice> controlRows;
        readonly List<Choice> updateRows;
        string playerName = "", serverAddress = "";
        List<Choice> modRows = new List<Choice>();
        string ModsDir { get { return Path.Combine(appDir, "mods"); } }

        static readonly Color Yellow = Color.FromArgb(245, 209, 26);
        static readonly Color Panel = Color.FromArgb(215, 14, 24, 34);
        static readonly Color PanelLight = Color.FromArgb(225, 28, 44, 60);
        static readonly Color TextColor = Color.FromArgb(236, 240, 244);
        static readonly Color TextDim = Color.FromArgb(150, 165, 180);
        readonly FontFamily titleFamily, bodyFamily;

        readonly bool autoPlay;   // FIFA14.exe --jogar: play as soon as the game is checked, close after
        bool autoPlayed;
        string installRoot = "";  // <chosen folder>\FIFA 14 PS4 of the last install

        public LauncherForm(bool autoPlay = false)
        {
            this.autoPlay = autoPlay;
            appDir = Path.GetDirectoryName(Application.ExecutablePath);
            dataDir = Path.Combine(appDir, "dados");
            artDir = Path.Combine(dataDir, "arte");
            iniPath = Path.Combine(appDir, "fifa14-launcher.ini");
            pythonExe = Path.Combine(appDir, "python", "python.exe");
            if (!File.Exists(pythonExe)) pythonExe = "python"; // development checkout
            ini = new Ini(iniPath);

            titleFamily = PickFamily("Bahnschrift SemiBold SemiConden", "Bahnschrift SemiBold Condensed",
                                     "Bahnschrift Condensed", "Bahnschrift", "Segoe UI Semibold", "Segoe UI");
            bodyFamily = PickFamily("Bahnschrift", "Segoe UI");

            tela = new Choice("tela", "Modo de tela", "Tela cheia ou janela. Também muda dentro do jogo (Opções de jogo > GRÁFICOS).",
                new[] { "cheia", "janela" }, new[] { "Tela cheia", "Janela" });
            janela = new Choice("janela", "Tamanho da janela", "Usado no modo janela.",
                new[] { "1280x720", "1600x900", "1920x1080", "2560x1440", "3840x2160" },
                new[] { "1280 x 720", "1600 x 900", "1920 x 1080", "2560 x 1440", "3840 x 2160" });
            render = new Choice("render", "Resolução do jogo", "Tamanho em que o jogo desenha a imagem. Abaixo de 1080p deixa o jogo mais leve (imagem menos nítida); acima pede uma placa de vídeo forte.",
                new[] { "1280x720", "1600x900", "1920x1080", "2560x1440", "3840x2160" },
                new[] { "1280 x 720 (PC fraco)", "1600 x 900", "1920 x 1080 (padrão)", "2560 x 1440", "3840 x 2160 (4K)" });
            aa = new Choice("aa", "Antisserrilhamento", "O MSAA do próprio jogo. O PS4 usa 2x.",
                new[] { "2", "4" }, new[] { "MSAA 2x (igual ao PS4)", "MSAA 4x" });
            fps = new Choice("fps", "Limite de FPS",
                "Padrão PS4: partida a 60, menus e cenas a 30, como no console. Acima de 60 é experimental.",
                new[] { "ps4", "60", "120", "livre" },
                new[] { "Padrão PS4", "60 FPS (menus e cenas também)", "120 FPS", "Sem limite" });
            vsync = new Choice("vsync", "VSync",
                "Sincroniza a imagem com o monitor para ela não \"rasgar\". Automático: sincroniza do jeito mais leve que a placa de vídeo tiver.",
                new[] { "auto", "1", "0" }, new[] { "Automático", "Ligado", "Desligado" });
            graphics = new List<Choice> { tela, janela, render, aa, fps, vsync };

            var sv = new List<string> { "" }; var sl = new List<string> { "Padrão do jogo" };
            var bv = new List<string> { "" }; var bl = new List<string> { "Padrão do jogo" };
            string tsv = Path.Combine(appDir, "launcher", "fifa14-assets.tsv");
            if (File.Exists(tsv))
                foreach (var line in File.ReadAllLines(tsv, Encoding.UTF8))
                {
                    var f = line.Split('\t');
                    if (f.Length < 3) continue;
                    if (f[0] == "stadium") { sv.Add(f[1]); sl.Add(f[2]); }
                    else if (f[0] == "ball") { bv.Add(f[1]); bl.Add(f[2]); }
                }
            estadio = new Choice("estadio", "Estádio", "Todas as partidas neste estádio, até na Copa (também dá para trocar no jogo).", sv.ToArray(), sl.ToArray());
            bola = new Choice("bola", "Bola", "Todas as partidas com esta bola.", bv.ToArray(), bl.ToArray());
            match = new List<Choice> { estadio, bola };
            modsSwitch = new Choice("mods", "Mods",
                "Liga ou desliga todos os mods de uma vez. Desligados, o jogo fica 100% original (nada é apagado).",
                new[] { "1", "0" }, new[] { "Ligados", "Desligados" });
            onlineSwitch = new Choice("online", "Jogar online",
                "Ligado: o jogo entra no servidor abaixo (Amistosos Online e Ultimate Team com os amigos). " +
                "Desligado: o jogo fica 100% offline, como antes.",
                new[] { "0", "1" }, new[] { "Desligado", "Ligado" });
            onlineName = new Choice("", "Nome do jogador",
                "Seu nome online (3 a 16 letras, números, _ ou -). É como os amigos veem você e convidam você.",
                new[] { "" }, new[] { "" });
            onlineName.Run = () => AskText("Nome do jogador", "Seu nome online (3 a 16 letras, números, _ ou -):", playerName,
                v => { if (ValidName(v)) { playerName = v; SaveOptions(); } else SetStatus("Nome inválido: use 3 a 16 letras, números, _ ou -.", true); });
            onlineServer = new Choice("", "Servidor",
                "Endereço do PC que hospeda o servidor (IP ou nome, ex.: 192.168.0.10 ou meuservidor.ddns.net). " +
                "Quem hospeda usa 127.0.0.1.",
                new[] { "" }, new[] { "" });
            onlineServer.Run = () => AskText("Servidor", "Endereço do servidor (IP ou nome):", serverAddress,
                v => { serverAddress = v.Trim(); SaveOptions(); });
            onlineHost = new Choice("", "Hospedar servidor neste PC",
                "Abre o servidor online neste PC (janela hospedar-servidor). Deixe aberto enquanto os amigos jogam; " +
                "na mesma casa eles usam o IP deste PC, pela internet é preciso liberar as portas no roteador.",
                new[] { "" }, new[] { "Abrir" });
            onlineHost.Run = HostServer;
            // read by the server of this PC (tools/fifa14_fut.py, moedas_infinitas), also while it runs
            infiniteCoins = new Choice("moedas_infinitas", "Moedas infinitas (Ultimate Team)",
                "Vale para o servidor hospedado neste PC: todos os clubes dele ficam com 10.000.000 de moedas e " +
                "comprar pacotes e jogadores não gasta nada. Muda na hora, sem reiniciar o servidor.",
                new[] { "0", "1" }, new[] { "Desligado", "Ligado" });
            onlineRows = new List<Choice> { onlineSwitch, onlineName, onlineServer, onlineHost, infiniteCoins };
            keysEdit = new Choice("", "Teclas do teclado",
                "Troque a tecla de cada botão do PS4 (padrão: Espaço = X, W A S D = andar, setas = analógico direito). " +
                "Vale na próxima vez que o jogo abrir. Controles de PS4/PS5/Xbox funcionam sem configurar.",
                new[] { "" }, new[] { "Trocar..." });
            keysEdit.Run = () =>
            {
                if (Teclado.Edit(this, Path.Combine(appDir, "bbport.ini"))) SetStatus("Teclas salvas. Valem na próxima vez que o jogo abrir.", false);
            };
            keysReset = new Choice("", "Restaurar teclas padrão", "Volta todas as teclas do teclado para o padrão do port.",
                new[] { "" }, new[] { "Restaurar" });
            keysReset.Run = () =>
            {
                try
                {
                    Teclado.Save(Path.Combine(appDir, "bbport.ini"), Teclado.Inputs.ToDictionary(i => i[0], i => i[2]));
                    SetStatus("Teclas do teclado voltaram ao padrão.", false);
                }
                catch (Exception e) { SetStatus("Não foi possível salvar: " + e.Message, true); }
            };
            controlRows = new List<Choice> { keysEdit, keysReset };
            // ATUALIZAR: the installed release and a manual check (the automatic one at start says
            // nothing when there is no update or GitHub cannot be reached)
            string installedRelease = Updater.Installed(appDir);
            var updateCheck = new Choice("", "Procurar atualização",
                "Versão instalada: " + (installedRelease == "" ? "desenvolvimento (não atualiza)" : installedRelease) +
                ". Consulta as versões publicadas do port e oferece a mais nova. Seus saves, mods e opções continuam como estão.",
                new[] { "" }, new[] { "Procurar" });
            updateCheck.Run = CheckForUpdateNow;
            updateRows = new List<Choice> { updateCheck };
            LoadOptions();
            RefreshMods();

            Text = "FIFA 14 - PC (Beta 3)";
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            DoubleBuffered = true;
            KeyPreview = true;
            BackColor = Color.Black;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
            using (var g = CreateGraphics()) scale = g.DpiX / 96f;
            var area = Screen.PrimaryScreen.WorkingArea;
            scale = Math.Min(scale, Math.Min(area.Width * 0.94f / W, area.Height * 0.94f / H));
            ClientSize = new Size((int)(W * scale), (int)(H * scale));

            MouseMove += (s, e) => { int h = HitIndex(e.Location); if (h != hover) { hover = h; Invalidate(); } };
            MouseLeave += (s, e) => { hover = -1; Invalidate(); };
            MouseDown += OnMouseDownForm;
            MouseWheel += OnWheel;
            KeyDown += OnKey;
            Shown += (s, e) => { RefreshSources(); if (!autoPlay) CheckForUpdate(); };
            FormClosing += (s, e) => SaveOptions();
        }

        static FontFamily PickFamily(params string[] names)
        {
            using (var installed = new InstalledFontCollection())
                foreach (var n in names)
                    foreach (var f in installed.Families)
                        if (string.Equals(f.Name, n, StringComparison.OrdinalIgnoreCase)) return new FontFamily(f.Name);
            return FontFamily.GenericSansSerif;
        }

        void LoadOptions()
        {
            ini.Load();
            gamePath = ini.Get("jogo", "");
            updatePath = ini.Get("update", "");
            useUpdate = ini.Get("usar_update", "1") == "1";
            tela.Load(ini, "cheia"); janela.Load(ini, "1600x900"); render.Load(ini, "1920x1080");
            aa.Load(ini, "2"); fps.Load(ini, "60"); vsync.Load(ini, "auto"); estadio.Load(ini, ""); bola.Load(ini, "");
            modsSwitch.Load(ini, "1");
            installRoot = ini.Get("instalacao", "");
            onlineSwitch.Load(ini, "0");
            infiniteCoins.Load(ini, "0");
            playerName = ini.Get("online_nome", "");
            serverAddress = ini.Get("online_servidor", "");
            RefreshOnlineLabels();
        }

        // ================================================================== online
        void RefreshOnlineLabels()
        {
            onlineName.Labels[0] = string.IsNullOrEmpty(playerName) ? "Escolher..." : playerName;
            onlineServer.Labels[0] = string.IsNullOrEmpty(serverAddress) ? "Escolher..." : serverAddress;
        }

        static bool ValidName(string v)
        {
            return v != null && v.Length >= 3 && v.Length <= 16 && v.All(ch => (ch < 128 && char.IsLetterOrDigit(ch)) || ch == '_' || ch == '-');
        }

        void AskText(string title, string prompt, string current, Action<string> done)
        {
            using (var f = new Form { Text = title, FormBorderStyle = FormBorderStyle.FixedDialog, StartPosition = FormStartPosition.CenterParent,
                                      MinimizeBox = false, MaximizeBox = false, ClientSize = new Size(420, 130), BackColor = Color.FromArgb(14, 24, 34) })
            {
                var label = new Label { Text = prompt, ForeColor = Color.White, Left = 14, Top = 14, Width = 392, Height = 22 };
                var box = new TextBox { Text = current ?? "", Left = 14, Top = 40, Width = 392 };
                var ok = new Button { Text = "OK", DialogResult = DialogResult.OK, Left = 236, Top = 84, Width = 80, BackColor = Color.FromArgb(245, 209, 26) };
                var cancel = new Button { Text = "Cancelar", DialogResult = DialogResult.Cancel, Left = 326, Top = 84, Width = 80, ForeColor = Color.White };
                f.Controls.AddRange(new Control[] { label, box, ok, cancel });
                f.AcceptButton = ok; f.CancelButton = cancel;
                if (f.ShowDialog(this) == DialogResult.OK) done(box.Text.Trim());
            }
            RefreshOnlineLabels();
            Invalidate();
        }

        void HostServer()
        {
            string cmd = Path.Combine(appDir, "hospedar-servidor.cmd");
            if (!File.Exists(cmd)) { SetStatus("hospedar-servidor.cmd não está na pasta do pacote.", true); return; }
            try { Process.Start(new ProcessStartInfo(cmd) { WorkingDirectory = appDir, UseShellExecute = true }); }
            catch (Exception e) { SetStatus("Não foi possível abrir o servidor: " + e.Message, true); return; }
            if (string.IsNullOrEmpty(serverAddress)) { serverAddress = "127.0.0.1"; SaveOptions(); RefreshOnlineLabels(); }
            SetStatus("Servidor aberto. Os amigos usam o IP deste PC na aba ONLINE.", false);
        }

        // ================================================================== mods
        // Mods that come with the package (launcher\mods-padrao, e.g. lendas-ut) go into mods once
        // each, as fifa14_run.py install_default_mods does: the update from Beta 2 does not copy the
        // mods folder, and the runner only runs when the game starts, so the MODS tab missed them.
        // mods\.mods-padrao lists the ones installed before; a mod the player removed is not put back.
        void InstallDefaultMods()
        {
            string src = Path.Combine(appDir, "launcher", "mods-padrao");
            if (!Directory.Exists(src)) return;
            string stamp = Path.Combine(ModsDir, ".mods-padrao");
            var done = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            try { foreach (var l in File.ReadAllLines(stamp)) if (l.Trim().Length > 0) done.Add(l.Trim()); } catch { }
            var added = new List<string>();
            foreach (var mod in Directory.GetDirectories(src))
            {
                string name = Path.GetFileName(mod);
                if (done.Contains(name)) continue;
                string dst = Path.Combine(ModsDir, name);
                if (!Directory.Exists(dst) && !Directory.Exists(Path.Combine(ModsDir, "_" + name)))
                {
                    try { CopyDir(mod, dst); }
                    catch { continue; }
                }
                added.Add(name);
            }
            if (added.Count == 0) return;
            done.UnionWith(added);
            try { File.WriteAllText(stamp, string.Join("\n", done.OrderBy(n => n, StringComparer.Ordinal)) + "\n", new UTF8Encoding(false)); } catch { }
        }

        static void CopyDir(string from, string to)
        {
            Directory.CreateDirectory(to);
            foreach (var f in Directory.GetFiles(from)) File.Copy(f, Path.Combine(to, Path.GetFileName(f)), true);
            foreach (var d in Directory.GetDirectories(from)) CopyDir(d, Path.Combine(to, Path.GetFileName(d)));
        }

        // Each folder in <package>\mods is a mod; a "_" in front of its name switches it off.
        void RefreshMods()
        {
            var rows = new List<Choice> { modsSwitch };
            try
            {
                Directory.CreateDirectory(ModsDir);
                InstallDefaultMods();
                foreach (var dir in Directory.GetDirectories(ModsDir).OrderBy(d => Path.GetFileName(d).TrimStart('_'), StringComparer.OrdinalIgnoreCase))
                {
                    string folder = Path.GetFileName(dir);
                    if (folder.StartsWith(".")) continue;
                    bool on = !folder.StartsWith("_");
                    string name = folder.TrimStart('_');
                    string hint = "Mod da pasta mods\\" + name + ".";
                    string readme = Path.Combine(dir, "LEIA-ME.txt");
                    if (File.Exists(readme))
                        try { hint = File.ReadAllText(readme, Encoding.UTF8).Trim(); } catch { }
                    if (hint.Length > 220) hint = hint.Substring(0, 220) + "…";
                    string title = name;
                    string nameFile = Path.Combine(dir, "nome.txt");
                    if (File.Exists(nameFile))
                        try { var t = File.ReadAllText(nameFile, Encoding.UTF8).Trim(); if (t.Length > 0) title = t; } catch { }
                    var c = new Choice("mod:" + name, title, hint, new[] { "on", "off" }, new[] { "Ligado", "Desligado" });
                    c.Index = on ? 0 : 1;
                    rows.Add(c);
                }
            }
            catch (Exception e) { SetStatus("Pasta de mods: " + e.Message, true); }
            var open = new Choice("", "Abrir pasta de mods",
                "Cada mod é uma pasta dentro de mods, com os arquivos no mesmo caminho que têm dentro dos .big do jogo " +
                "(ex.: data\\ui\\game\\overlays\\overlay_9002.big). Coloque a pasta do mod lá e volte para esta aba.",
                new[] { "" }, new[] { "Abrir" });
            open.Run = () => { try { Process.Start("explorer.exe", "\"" + ModsDir + "\""); } catch { } };
            var addZip = new Choice("", "Adicionar mod (.zip)",
                "Escolha o .zip de um mod (uniformes, bolas, escudos, placares, elencos...). Ele vai para a pasta mods e já fica ligado. " +
                "Se dois mods trocam o mesmo arquivo, vale o que está mais abaixo nesta lista (ordem alfabética).",
                new[] { "" }, new[] { "Escolher..." });
            addZip.Run = AddZipMod;
            rows.Add(addZip);
            rows.Add(open);
            if (!Directory.Exists(Path.Combine(ModsDir, "placar-laliga-1314")) && !Directory.Exists(Path.Combine(ModsDir, "_placar-laliga-1314")))
            {
                var laliga = new Choice("", "Adicionar placar La Liga 13/14",
                    "Placar da transmissão da La Liga 2013/14: tempo na caixa branca, painel azul, filetes com as cores dos times. " +
                    "É montado a partir do seu próprio jogo na próxima vez que você jogar.",
                    new[] { "" }, new[] { "Adicionar" });
                laliga.Run = AddLaLigaScoreboard;
                rows.Add(laliga);
            }
            modRows = rows;
            if (tab == 4 && focus >= modRows.Count) focus = modRows.Count - 1;
        }

        // A mod's zip -> mods\<zip name>. A zip whose files all sit in one top folder (other than
        // "data") is unpacked without that folder, so mods\<name>\data\... is what the game gets.
        void AddZipMod()
        {
            string zip;
            using (var d = new OpenFileDialog { Title = "Escolha o .zip do mod", Filter = "Mod (*.zip)|*.zip" })
            {
                if (d.ShowDialog(this) != DialogResult.OK) return;
                zip = d.FileName;
            }
            try
            {
                string name = new string(Path.GetFileNameWithoutExtension(zip).Select(ch => Path.GetInvalidFileNameChars().Contains(ch) ? '_' : ch).ToArray()).Trim().TrimStart('_', '.');
                if (name.Length == 0) name = "mod";
                string dir = Path.Combine(ModsDir, name);
                if (Directory.Exists(dir) || Directory.Exists(Path.Combine(ModsDir, "_" + name)))
                {
                    if (MessageBox.Show(this, "Já existe um mod chamado \"" + name + "\". Substituir?", "Mods", MessageBoxButtons.YesNo) != DialogResult.Yes) return;
                    foreach (var old in new[] { dir, Path.Combine(ModsDir, "_" + name) })
                        if (Directory.Exists(old)) Directory.Delete(old, true);
                }
                using (var archive = System.IO.Compression.ZipFile.OpenRead(zip))
                {
                    var files = archive.Entries.Where(e => e.Name.Length > 0).ToList();
                    if (files.Count == 0) { SetStatus("O zip está vazio.", true); return; }
                    var tops = files.Select(e => e.FullName.Replace('\\', '/').Split('/')).Select(a => a.Length > 1 ? a[0] : "").Distinct().ToList();
                    string strip = tops.Count == 1 && tops[0] != "" && !tops[0].Equals("data", StringComparison.OrdinalIgnoreCase) ? tops[0] + "/" : "";
                    string root = Path.GetFullPath(dir) + Path.DirectorySeparatorChar;
                    foreach (var e in files)
                    {
                        string rel = e.FullName.Replace('\\', '/');
                        if (strip.Length > 0) rel = rel.Substring(strip.Length);
                        string target = Path.GetFullPath(Path.Combine(dir, rel.Replace('/', Path.DirectorySeparatorChar)));
                        if (!target.StartsWith(root, StringComparison.OrdinalIgnoreCase)) continue; // "../" paths stay out
                        Directory.CreateDirectory(Path.GetDirectoryName(target));
                        System.IO.Compression.ZipFileExtensions.ExtractToFile(e, target, true);
                    }
                    if (!File.Exists(Path.Combine(dir, "nome.txt"))) File.WriteAllText(Path.Combine(dir, "nome.txt"), name, new UTF8Encoding(false));
                    bool hasData = Directory.Exists(Path.Combine(dir, "data")) || File.Exists(Path.Combine(dir, "receita.txt"));
                    SetStatus(hasData ? "Mod \"" + name + "\" adicionado e ligado. Vale na próxima vez que o jogo abrir."
                                      : "Mod \"" + name + "\" adicionado, mas não tem a pasta data: confira se é um mod para este port.", !hasData);
                }
            }
            catch (Exception e) { SetStatus("Não foi possível adicionar o mod: " + e.Message, true); }
            RefreshMods();
            Invalidate();
        }

        void AddLaLigaScoreboard()
        {
            try
            {
                string dir = Path.Combine(ModsDir, "placar-laliga-1314");
                Directory.CreateDirectory(dir);
                File.WriteAllText(Path.Combine(dir, "receita.txt"), "placar-laliga-1314\r\n");
                File.WriteAllText(Path.Combine(dir, "nome.txt"), "Placar La Liga 13/14", new UTF8Encoding(false));
                File.WriteAllText(Path.Combine(dir, "LEIA-ME.txt"),
                    "Placar da La Liga 2013/14 (transmissão de TV): tempo na caixa branca, painel azul, filetes com as cores dos times. " +
                    "Feito a partir do seu próprio jogo.", new UTF8Encoding(false));
                SetStatus("Placar La Liga 13/14 adicionado: ele é montado a partir do seu jogo quando você clicar em Jogar.", false);
            }
            catch (Exception e) { SetStatus("Não foi possível adicionar o placar: " + e.Message, true); }
            RefreshMods();
        }

        void ToggleMod(Choice c)
        {
            string name = c.Key.Substring(4);
            string on = Path.Combine(ModsDir, name), off = Path.Combine(ModsDir, "_" + name);
            try
            {
                if (Directory.Exists(on)) Directory.Move(on, off);
                else if (Directory.Exists(off)) Directory.Move(off, on);
            }
            catch (Exception e) { SetStatus("Não foi possível mudar o mod " + name + ": " + e.Message, true); }
            RefreshMods();
        }

        void SaveOptions()
        {
            ini.Load(); // the game may have written graphics choices while it ran
            ini.Set("jogo", gamePath); ini.Set("update", updatePath); ini.Set("usar_update", useUpdate ? "1" : "0");
            foreach (var c in graphics.Concat(match)) ini.Set(c.Key, c.Value);
            ini.Set(modsSwitch.Key, modsSwitch.Value);
            ini.Set("instalacao", installRoot);
            ini.Set(onlineSwitch.Key, onlineSwitch.Value);
            ini.Set(infiniteCoins.Key, infiniteCoins.Value);
            ini.Set("online_nome", playerName);
            ini.Set("online_servidor", serverAddress);
            ini.Save();
        }

        // ================================================================== sources and checks
        void RefreshSources()
        {
            problems.Clear();
            gameOk = updateOk = false; updateHasWorldCup = false;
            gameInfo = string.IsNullOrEmpty(gamePath) ? "Nenhum jogo selecionado" : "Verificando...";
            updateInfo = string.IsNullOrEmpty(updatePath) ? "Nenhum update (opcional)" : "Verificando...";
            Invalidate();
            if (string.IsNullOrEmpty(gamePath)) { SetStatus("Escolha o jogo na aba JOGO (pasta, PKG ou ISO).", false); return; }
            string g = gamePath, u = useUpdate ? updatePath : "";
            ThreadPool.QueueUserWorkItem(_ =>
            {
                string err;
                string gameRoot = Source.Resolve(g, dataDir, out err, msg => BeginInvoke(new Action(() => SetStatus(msg, false))));
                string updRoot = "";
                string uerr = null;
                if (!string.IsNullOrEmpty(u)) updRoot = Source.Resolve(u, dataDir, out uerr, msg => BeginInvoke(new Action(() => SetStatus(msg, false))));
                Dictionary<string, object> info = null;
                string output = "";
                if (gameRoot != null)
                    info = RunCheck(gameRoot, updRoot, out output);
                BeginInvoke(new Action(() => ApplyCheck(gameRoot, err, updRoot, uerr, info, output)));
            });
        }

        Dictionary<string, object> RunCheck(string game, string update, out string output)
        {
            output = "";
            try
            {
                var args = "-X utf8 \"" + Path.Combine(appDir, "scripts", "fifa14_run.py") + "\" --check --game \"" + game + "\" --data \"" + dataDir + "\"";
                if (!string.IsNullOrEmpty(update)) args += " --update \"" + update + "\"";
                var psi = new ProcessStartInfo(pythonExe, args)
                { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = appDir,
                  StandardOutputEncoding = Encoding.UTF8 };
                using (var p = Process.Start(psi))
                {
                    output = p.StandardOutput.ReadToEnd() + p.StandardError.ReadToEnd();
                    p.WaitForExit();
                }
                foreach (var line in output.Split('\n'))
                    if (line.TrimStart().StartsWith("{"))
                        return new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(line.Trim());
            }
            catch (Exception e) { output += e.Message; }
            return null;
        }

        static string Str(Dictionary<string, object> d, string k)
        {
            object v; return d != null && d.TryGetValue(k, out v) && v != null ? v.ToString() : "";
        }

        void ApplyCheck(string gameRoot, string err, string updRoot, string uerr, Dictionary<string, object> info, string output)
        {
            problems.Clear();
            if (gameRoot == null) { gameInfo = "Não foi possível usar: " + err; problems.Add(err); }
            if (!string.IsNullOrEmpty(uerr)) { updateInfo = "Não foi possível usar: " + uerr; problems.Add(uerr); }
            if (info != null)
            {
                var g = info["game"] as Dictionary<string, object>;
                var u = info["update"] as Dictionary<string, object>;
                if (g != null)
                {
                    gameOk = true;
                    gameInfo = (Str(g, "TITLE") == "" ? "Jogo" : Str(g, "TITLE")) + "  ·  " + Str(g, "TITLE_ID") + "  ·  versão " + Str(g, "APP_VER");
                    LoadArtAsync(Str(g, "root"), u != null ? Str(u, "root") : "");
                }
                if (u != null)
                {
                    var missing = u.ContainsKey("missing") ? u["missing"] as System.Collections.ArrayList : null;
                    updateOk = missing == null || missing.Count == 0; // incomplete: play the base game
                    updateHasWorldCup = Str(u, "worldcup") == "True";
                    updateInfo = !updateOk ? "Update incompleto: faltam " + missing.Count + " arquivo(s) (veja o aviso abaixo)"
                        : "Update com a Copa do Mundo FIFA Brasil 2014";
                }
                var list = info["problems"] as System.Collections.ArrayList;
                if (list != null) foreach (var p in list) problems.Add(p.ToString());
            }
            else if (gameRoot != null) problems.Add("Falha ao verificar: " + output.Trim());
            if (!useUpdate && !string.IsNullOrEmpty(updatePath)) updateInfo = "Update desligado";
            if (problems.Count > 0) { gameOk = gameOk && problems.All(p => p.StartsWith("update")); SetStatus(problems[0], true); }
            else SetStatus(gameOk ? "Pronto para jogar." : "", false);
            Invalidate();
            if (autoPlay && !autoPlayed)
            {
                autoPlayed = true;
                if (gameOk) Play(); // otherwise the launcher stays open with the reason
            }
        }

        void SetStatus(string text, bool error)
        {
            status = text; statusError = error; Invalidate();
        }

        // ================================================================== port updates (Updater.cs)
        void CheckForUpdate()
        {
            new Thread(() =>
            {
                UpdateInfo u = null;
                try { u = Updater.Check(appDir); } catch { } // offline or GitHub unreachable: say nothing
                if (u != null) try { BeginInvoke(new Action(() => OfferUpdate(u))); } catch { }
            }) { IsBackground = true }.Start();
        }

        // the ATUALIZAR tab's button: says so when there is nothing new or GitHub cannot be reached
        void CheckForUpdateNow()
        {
            if (busy) return;
            if (Updater.Installed(appDir) == "") { SetStatus("Esta é uma versão de desenvolvimento: não procura atualizações.", false); return; }
            SetStatus("Procurando atualização...", false);
            new Thread(() =>
            {
                UpdateInfo u = null; string err = null;
                try { u = Updater.Check(appDir); } catch (Exception e) { err = e.Message; }
                try
                {
                    BeginInvoke(new Action(() =>
                    {
                        if (u != null) OfferUpdate(u);
                        else if (err != null) SetStatus("Não foi possível procurar atualização (sem internet?): " + err, true);
                        else SetStatus("Você já tem a versão mais nova (" + Updater.Installed(appDir) + ").", false);
                    }));
                }
                catch { }
            }) { IsBackground = true }.Start();
        }

        void OfferUpdate(UpdateInfo u)
        {
            if (busy || (gameProcess != null && !gameProcess.HasExited)) return;
            string notes = (u.Notes ?? "").Trim();
            if (notes.Length > 700) notes = notes.Substring(0, 700) + "…";
            string text = "Saiu uma nova versão do port: " + u.Tag + " (você tem " + Updater.Installed(appDir) + ").\r\n\r\n" +
                          (notes.Length > 0 ? notes + "\r\n\r\n" : "") +
                          "Atualizar agora? O launcher fecha e abre de novo sozinho.\r\n" +
                          "Seus saves, mods e opções continuam como estão.";
            if (MessageBox.Show(this, text, "Atualização do FIFA 14 PC", MessageBoxButtons.YesNo, MessageBoxIcon.Information) != DialogResult.Yes)
            {
                SetStatus("Atualização " + u.Tag + " disponível (você pode atualizar na próxima vez que abrir o launcher).", false);
                return;
            }
            busy = true;
            new Thread(() =>
            {
                try
                {
                    string root = Updater.Download(appDir, u, msg => BeginInvoke(new Action(() => SetStatus(msg, false))));
                    BeginInvoke(new Action(() =>
                    {
                        SetStatus("Instalando " + u.Tag + "... o launcher abre de novo em instantes.", false);
                        Updater.ApplyAfterExit(appDir, root);
                        Close();
                    }));
                }
                catch (Exception e)
                {
                    var inner = e is AggregateException && e.InnerException != null ? e.InnerException : e;
                    BeginInvoke(new Action(() => { busy = false; SetStatus("Não foi possível atualizar: " + inner.Message, true); }));
                }
            }) { IsBackground = true }.Start();
        }

        void PickSource(bool forUpdate)
        {
            using (var dlg = new OpenFileDialog())
            {
                dlg.Title = forUpdate ? "Escolha o update: eboot.bin da pasta, ou o .pkg" : "Escolha o jogo: eboot.bin da pasta, o .pkg ou o .iso";
                dlg.Filter = "Jogo de PS4 (eboot.bin, .pkg, .iso)|eboot.bin;*.pkg;*.iso|Todos os arquivos|*.*";
                dlg.CheckFileExists = true;
                if (dlg.ShowDialog(this) != DialogResult.OK) return;
                string p = dlg.FileName;
                if (Path.GetFileName(p).Equals("eboot.bin", StringComparison.OrdinalIgnoreCase)) p = Path.GetDirectoryName(p);
                string what = forUpdate ? "o update" : "o jogo";
                var answer = MessageBox.Show(this,
                    "Quer instalar " + what + " numa pasta?\r\n\r\n" +
                    "Sim: você escolhe onde instalar. " + (forUpdate ? "O update" : "O jogo") + " é copiado para lá" +
                    (Source.IsPkg(p) ? " (o PKG é extraído)" : "") + " e a pasta ganha os atalhos \"FIFA 14\" (abre o jogo direto) " +
                    "e \"FIFA 14 Launcher\".\r\n\r\n" +
                    "Não: usar " + what + " direto de onde está, sem copiar.",
                    "Instalar o FIFA 14", MessageBoxButtons.YesNoCancel, MessageBoxIcon.Question);
                if (answer == DialogResult.Cancel) return;
                if (answer == DialogResult.Yes) { InstallSource(p, forUpdate); return; }
                if (forUpdate) { updatePath = p; useUpdate = true; } else gamePath = p;
                SaveOptions();
                RefreshSources();
            }
        }

        void InstallSource(string source, bool forUpdate)
        {
            string root = installRoot;
            if (root == "" || !forUpdate)
            {
                using (var fb = new FolderBrowserDialog())
                {
                    fb.Description = "Escolha onde instalar o FIFA 14 (será criada a pasta \"" + Installer.FolderName + "\" dentro dela).";
                    fb.ShowNewFolderButton = true;
                    if (installRoot != "") fb.SelectedPath = Path.GetDirectoryName(installRoot);
                    if (fb.ShowDialog(this) != DialogResult.OK) return;
                    root = Path.Combine(fb.SelectedPath, Installer.FolderName);
                }
            }
            string target = Installer.Target(root, forUpdate);
            if (Directory.Exists(target) && Directory.EnumerateFileSystemEntries(target).Any() &&
                MessageBox.Show(this, "Já existe uma instalação em:\r\n" + target + "\r\n\r\nSubstituir?", "Instalar o FIFA 14",
                                MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes) return;
            long need = Installer.SizeOf(source);
            try
            {
                long free = new DriveInfo(Path.GetPathRoot(Path.GetFullPath(root))).AvailableFreeSpace;
                if (need > 0 && free < need + (256L << 20))
                {
                    SetStatus(string.Format("Espaço insuficiente em {0}: precisa de {1:0.0} GB, há {2:0.0} GB livres.",
                                            Path.GetPathRoot(root), need / 1073741824.0, free / 1073741824.0), true);
                    return;
                }
            }
            catch { }
            busy = true;
            SetStatus("Instalando " + (forUpdate ? "o update" : "o jogo") + " em " + target + "...", false);
            ThreadPool.QueueUserWorkItem(_ =>
            {
                Action<string> progress = msg => BeginInvoke(new Action(() => SetStatus(msg, false)));
                try
                {
                    Installer.Run(source, target, dataDir, progress);
                    Installer.MakeShortcuts(root, appDir);
                    BeginInvoke(new Action(() =>
                    {
                        busy = false;
                        installRoot = root;
                        if (forUpdate) { updatePath = target; useUpdate = true; } else gamePath = target;
                        SaveOptions();
                        RefreshSources();
                        SetStatus("Instalado em " + root + ". Lá estão os atalhos \"FIFA 14\" e \"FIFA 14 Launcher\".", false);
                    }));
                }
                catch (Exception e)
                {
                    BeginInvoke(new Action(() => { busy = false; SetStatus("Não foi possível instalar: " + e.Message, true); }));
                }
            });
        }

        // ================================================================== art from the game
        void LoadArtAsync(string gameRoot, string updateRoot)
        {
            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    Directory.CreateDirectory(artDir);
                    var bg = Art.LoadFile(Path.Combine(gameRoot, "sce_sys", "pic1.png"));
                    var p0 = Art.LoadFile(Path.Combine(gameRoot, "sce_sys", "pic0.png"));
                    Image wcBg = null, wcBanner = null, wcKick = null, wcChal = null;
                    if (!string.IsNullOrEmpty(updateRoot))
                    {
                        var big = Path.Combine(updateRoot, "data_worldcup.big");
                        if (File.Exists(big))
                        {
                            wcBg = Art.FromBig(big, "data/ui/imgassets/tiles/worldcupbackgrounds/tilebg_hl_extralrg.dds", artDir);
                            wcBanner = Art.FromBig(big, "data/ui/imgassets/tiles/mainhub/worldcuplarge.dds", artDir);
                            wcKick = Art.FromBig(big, "data/ui/imgassets/tiles/mainhub/worldcupkickoff.dds", artDir);
                            wcChal = Art.FromBig(big, "data/ui/imgassets/tiles/mainhub/worldcupchallenges.dds", artDir);
                        }
                    }
                    lock (artLock)
                    {
                        artBackground = bg; artPic0 = p0; artBackgroundWc = wcBg; artWcBanner = wcBanner;
                        artWcKickoff = wcKick; artWcChallenges = wcChal;
                    }
                }
                catch { }
                try { BeginInvoke(new Action(Invalidate)); } catch { }
            });
        }

        bool WorldCupActive { get { return useUpdate && updateOk && updateHasWorldCup; } }

        // ================================================================== play
        void Play()
        {
            if (busy) return;
            if (!gameOk) { tab = 1; focus = 0; SetStatus(string.IsNullOrEmpty(gamePath) ? "Escolha o jogo primeiro." : (problems.Count > 0 ? problems[0] : "O jogo ainda não foi verificado."), true); return; }
            if (Process.GetProcessesByName("sacredfire-game").Length > 0) { SetStatus("O jogo já está aberto.", true); return; }
            if (onlineSwitch.Value == "1" && (!ValidName(playerName) || string.IsNullOrEmpty(serverAddress)))
            {
                tab = 5; focus = ValidName(playerName) ? 2 : 1;
                SetStatus(ValidName(playerName) ? "Online ligado: escolha o servidor." : "Online ligado: escolha o seu nome de jogador.", true);
                return;
            }
            SaveOptions();
            busy = true;
            SetStatus("Preparando o jogo...", false);
            string g = gamePath, u = (useUpdate && updateOk) ? updatePath : "";
            ThreadPool.QueueUserWorkItem(_ =>
            {
                string err, uerr = null;
                Action<string> progress = msg => BeginInvoke(new Action(() => SetStatus(msg, false)));
                string gameRoot = Source.Resolve(g, dataDir, out err, progress);
                string updRoot = string.IsNullOrEmpty(u) ? "" : Source.Resolve(u, dataDir, out uerr, progress);
                if (gameRoot == null || updRoot == null)
                {
                    BeginInvoke(new Action(() => { busy = false; SetStatus(err ?? uerr, true); }));
                    return;
                }
                BeginInvoke(new Action(() => StartRunner(gameRoot, updRoot, Source.IsIso(g))));
            });
        }

        void StartRunner(string gameRoot, string updRoot, bool copy)
        {
            var args = "-X utf8 \"" + Path.Combine(appDir, "scripts", "fifa14_run.py") + "\" --game \"" + gameRoot + "\" --data \"" + dataDir + "\"";
            if (!string.IsNullOrEmpty(updRoot)) args += " --update \"" + updRoot + "\"";
            if (copy) args += " --copy";
            var psi = new ProcessStartInfo(pythonExe, args)
            { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
              WorkingDirectory = appDir, StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8 };
            var env = psi.EnvironmentVariables;
            foreach (var v in new[] { "BB_FULLSCREEN", "BB_WINDOW_SIZE", "BB_FIFA_RES", "BB_FIFA_MSAA", "BB_FIFA_STADIUM", "BB_FIFA_BALL", "BB_VBLANK_HZ", "BB_FIFA_60", "BB_TIMEOUT" })
                env.Remove(v);
            if (tela.Value == "cheia") env["BB_FULLSCREEN"] = "1"; else { env["BB_FULLSCREEN"] = "0"; env["BB_WINDOW_SIZE"] = janela.Value; }
            if (render.Value != "1920x1080") env["BB_FIFA_RES"] = render.Value;
            if (aa.Value != "2") env["BB_FIFA_MSAA"] = aa.Value;
            if (estadio.Value != "") env["BB_FIFA_STADIUM"] = estadio.Value;
            if (bola.Value != "") env["BB_FIFA_BALL"] = bola.Value;
            env.Remove("BB_FIFA_MODS");
            env["BB_FIFA_MODS_DIR"] = ModsDir;
            if (modsSwitch.Value == "0") env["BB_FIFA_MODS"] = "0";
            env["BB_PRESENT_MODE"] = vsync.Value == "1" ? "Fifo" : vsync.Value == "0" ? "Immediate" : "Auto";
            if (fps.Value == "ps4") env["BB_FIFA_60"] = "0";
            else if (fps.Value == "120") env["BB_VBLANK_HZ"] = "120";
            else if (fps.Value == "livre") env["BB_VBLANK_HZ"] = "480";
            env["BB_FIFA_LAUNCHER_INI"] = iniPath;
            foreach (var v in new[] { "BB_ONLINE_SERVER", "BB_USER_NAME", "BB_PRESENCE_DIR", "BB_PEER_NAME", "BB_FIFA_INI" })
                env.Remove(v);
            if (onlineSwitch.Value == "1")
            {
                env["BB_ONLINE_SERVER"] = serverAddress;
                env["BB_USER_NAME"] = playerName;
                env["BB_FIFA_INI"] = "FUT_ENABLE_MENU=1"; // Ultimate Team without the EA store ownership check
            }
            try
            {
                gameProcess = Process.Start(psi);
            }
            catch (Exception e) { busy = false; SetStatus("Não foi possível iniciar o Python do pacote: " + e.Message, true); return; }
            var lastLines = new List<string>();
            DataReceivedEventHandler onLine = (s, e) =>
            {
                if (e.Data == null) return;
                string line = e.Data.Trim();
                lock (lastLines) { lastLines.Add(line); if (lastLines.Count > 12) lastLines.RemoveAt(0); }
                if (line.StartsWith("fifa14_run: "))
                {
                    string msg = line.Substring(12);
                    BeginInvoke(new Action(() =>
                    {
                        if (msg.StartsWith("ERRO")) SetStatus(msg, true);
                        else SetStatus(msg.StartsWith("iniciando") ? "Jogo aberto. Bom jogo!" : char.ToUpper(msg[0]) + msg.Substring(1), false);
                        if (msg.StartsWith("iniciando")) WindowState = FormWindowState.Minimized;
                    }));
                }
            };
            gameProcess.OutputDataReceived += onLine;
            gameProcess.ErrorDataReceived += onLine;
            gameProcess.BeginOutputReadLine();
            gameProcess.BeginErrorReadLine();
            gameProcess.EnableRaisingEvents = true;
            gameProcess.Exited += (s, e) => BeginInvoke(new Action(() =>
            {
                busy = false;
                int code = gameProcess.ExitCode;
                if (autoPlay && code == 0) { LoadOptions(); Close(); return; } // "FIFA 14.exe": back to the desktop
                WindowState = FormWindowState.Normal; Activate();
                LoadOptions(); // choices made inside the game (GRÁFICOS) show here too
                if (code == 0) SetStatus("Jogo encerrado.", false);
                else if (code == 2) { if (!statusError) SetStatus("Não foi possível preparar o jogo. Veja os logs.", true); }
                else SetStatus("O jogo fechou com erro (código " + code + "). Veja a pasta de logs.", true);
            }));
        }

        void OpenLogs()
        {
            string dir = Path.Combine(dataDir, "logs");
            Directory.CreateDirectory(dir);
            Process.Start("explorer.exe", "\"" + dir + "\"");
        }

        // ================================================================== input
        int HitIndex(Point p)
        {
            float x = p.X / scale, y = p.Y / scale;
            for (int i = hots.Count - 1; i >= 0; i--) if (hots[i].Rect.Contains(x, y)) return i;
            return -1;
        }

        [DllImport("user32.dll")] static extern bool ReleaseCapture();
        [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr h, int msg, int w, int l);

        void OnMouseDownForm(object sender, MouseEventArgs e)
        {
            int h = HitIndex(e.Location);
            if (h >= 0 && e.Button == MouseButtons.Left)
            {
                if (hots[h].Focus >= 0) focus = hots[h].Focus;
                hots[h].Click();
                Invalidate();
                return;
            }
            if (e.Button == MouseButtons.Left && e.Y / scale < 64)
            {
                ReleaseCapture(); SendMessage(Handle, 0xA1, 2, 0); // drag the window by its top bar
            }
        }

        void OnWheel(object sender, MouseEventArgs e)
        {
            var rows = RowsOfTab();
            if (rows == null || focus >= rows.Count) return;
            Step(rows[focus], e.Delta > 0 ? -1 : 1);
        }

        List<Choice> RowsOfTab() { return tab == 2 ? graphics : tab == 3 ? match : tab == 4 ? modRows : tab == 5 ? onlineRows : tab == 6 ? controlRows : tab == 7 ? updateRows : null; }

        void Step(Choice c, int d)
        {
            if (c.Run != null) { c.Run(); Invalidate(); return; }
            if (c.Key.StartsWith("mod:")) { ToggleMod(c); Invalidate(); return; }
            c.Index = (c.Index + d + c.Values.Length) % c.Values.Length;
            SaveOptions();
            Invalidate();
        }

        int FocusCount() { return tab == 0 ? 4 : tab == 1 ? 4 : RowsOfTab().Count; }

        void OnKey(object sender, KeyEventArgs e)
        {
            var rows = RowsOfTab();
            switch (e.KeyCode)
            {
                case Keys.Q: case Keys.PageUp: tab = (tab + TabCount - 1) % TabCount; focus = 0; if (tab == 4) RefreshMods(); break;
                case Keys.E: case Keys.PageDown: case Keys.Tab: tab = (tab + 1) % TabCount; focus = 0; if (tab == 4) RefreshMods(); break;
                case Keys.Up: focus = (focus + FocusCount() - 1) % FocusCount(); break;
                case Keys.Down: focus = (focus + 1) % FocusCount(); break;
                case Keys.Left: if (rows != null) Step(rows[focus], -1); else focus = (focus + FocusCount() - 1) % FocusCount(); break;
                case Keys.Right: if (rows != null) Step(rows[focus], 1); else focus = (focus + 1) % FocusCount(); break;
                case Keys.Enter: case Keys.Space:
                    if (rows != null && focus < rows.Count && rows[focus].Run != null) Step(rows[focus], 1);
                    else if (rows != null) Play();
                    else foreach (var h in hots) if (h.Focus == focus) { h.Click(); break; }
                    break;
                case Keys.Escape: Close(); break;
                default: return;
            }
            e.Handled = true; e.SuppressKeyPress = true;
            Invalidate();
        }

        // ================================================================== drawing
        Hot AddHot(RectangleF r, Action click, int focusIndex)
        {
            var h = new Hot { Rect = r, Click = click, Focus = focusIndex };
            hots.Add(h); return h;
        }

        bool IsHot(RectangleF r)
        {
            return hover >= 0 && hover < hots.Count && hots[hover].Rect == r;
        }

        Font F(float size, FontStyle style = FontStyle.Regular, bool title = true)
        {
            return new Font(title ? titleFamily : bodyFamily, size, style, GraphicsUnit.Pixel);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
            g.PixelOffsetMode = PixelOffsetMode.HighQuality;
            g.ScaleTransform(scale, scale);
            var hoverRect = hover >= 0 && hover < hots.Count ? hots[hover].Rect : RectangleF.Empty;
            hots.Clear();

            DrawBackground(g);
            DrawTopBar(g);
            switch (tab)
            {
                case 0: DrawHome(g); break;
                case 1: DrawSources(g); break;
                case 2: DrawRows(g, "GRÁFICOS", graphics); break;
                case 3: DrawRows(g, "PARTIDA", match); break;
                case 4: DrawRows(g, "MODS", modRows); break;
                case 5: DrawRows(g, "ONLINE", onlineRows); break;
                case 6: DrawRows(g, "CONTROLES", controlRows); break;
                case 7: DrawRows(g, "ATUALIZAR", updateRows); break;
            }
            DrawFooter(g);
            // hover survives the rebuild of the hot list when the rectangle is the same
            hover = -1;
            for (int i = 0; i < hots.Count; i++) if (hots[i].Rect == hoverRect) hover = i;
        }

        void DrawCover(Graphics g, Image img, RectangleF dst, float alpha = 1f, float focusX = 0.5f)
        {
            float s = Math.Max(dst.Width / img.Width, dst.Height / img.Height);
            float w = dst.Width / s, h = dst.Height / s;
            var src = new RectangleF((img.Width - w) * focusX, (img.Height - h) * 0.5f, w, h);
            if (alpha >= 1f) { g.DrawImage(img, dst, src, GraphicsUnit.Pixel); return; }
            var cm = new ColorMatrix { Matrix33 = alpha };
            using (var ia = new ImageAttributes())
            {
                ia.SetColorMatrix(cm);
                g.DrawImage(img, new[] { dst.Location, new PointF(dst.Right, dst.Top), new PointF(dst.Left, dst.Bottom) }, src, GraphicsUnit.Pixel, ia);
            }
        }

        void DrawBackground(Graphics g)
        {
            var all = new RectangleF(0, 0, W, H);
            Image bg;
            lock (artLock) bg = WorldCupActive && artBackgroundWc != null ? artBackgroundWc : artBackground;
            if (bg != null) lock (artLock) DrawCover(g, bg, all, 1f, 0.35f);
            else
            {
                // before a game is chosen: night stadium colours and pitch stripes
                using (var b = new LinearGradientBrush(all, Color.FromArgb(8, 18, 34), Color.FromArgb(6, 46, 30), 70f)) g.FillRectangle(b, all);
                for (int i = 0; i < 12; i++)
                    using (var b = new SolidBrush(Color.FromArgb(i % 2 == 0 ? 10 : 0, 255, 255, 255)))
                        g.FillRectangle(b, 0, 380 + i * 30, W, 30);
                using (var p = new Pen(Color.FromArgb(40, 255, 255, 255), 2)) { g.DrawEllipse(p, W / 2 - 90, 470, 180, 120); g.DrawLine(p, W / 2, 380, W / 2, H); }
                for (int i = 0; i < 4; i++)
                    using (var b = new PathGradientBrush(new[] { new PointF(150 + i * 330, -40), new PointF(60 + i * 330, 360), new PointF(260 + i * 330, 360) })
                    { CenterColor = Color.FromArgb(46, 255, 255, 230), SurroundColors = new[] { Color.FromArgb(0, 255, 255, 255) } })
                        g.FillPolygon(b, new[] { new PointF(150 + i * 330, -40), new PointF(60 + i * 330, 360), new PointF(260 + i * 330, 360) });
            }
            using (var b = new LinearGradientBrush(new RectangleF(0, 0, W, 170), Color.FromArgb(200, 0, 0, 0), Color.FromArgb(0, 0, 0, 0), 90f)) g.FillRectangle(b, 0, 0, W, 170);
            using (var b = new LinearGradientBrush(new RectangleF(0, H - 190, W, 190), Color.FromArgb(0, 0, 0, 0), Color.FromArgb(215, 0, 0, 0), 90f)) g.FillRectangle(b, 0, H - 190, W, 190);
            using (var b = new SolidBrush(Color.FromArgb(55, 0, 8, 16))) g.FillRectangle(b, all);
        }

        void DrawTopBar(Graphics g)
        {
            // FIFA 14 wordmark, the "14" in the game's yellow
            using (var f = F(40, FontStyle.Bold))
            {
                g.DrawString("FIFA", f, Brushes.White, 36, 14);
                float w = g.MeasureString("FIFA", f).Width;
                using (var yb = new SolidBrush(Yellow)) g.DrawString("14", f, yb, 36 + w - 12, 14);
            }
            using (var f = F(13, FontStyle.Bold))
            {
                var r = new RectangleF(160, 32, 92, 22);
                using (var b = new SolidBrush(Yellow)) FillSlanted(g, b, r, 6);
                var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
                using (var t = new SolidBrush(Color.FromArgb(20, 20, 20))) g.DrawString("PC · BETA 3", f, t, r, sf);
            }
            // tabs, like the game's INÍCIO / JOGAR / ... bar
            string[] tabs = { "INÍCIO", "JOGO", "GRÁFICOS", "PARTIDA", "MODS", "ONLINE", "CONTROLES", "ATUALIZAR" };
            float x = 36, y = 86;
            using (var f = F(20, FontStyle.Bold))
                for (int i = 0; i < tabs.Length; i++)
                {
                    float w = g.MeasureString(tabs[i], f).Width + 34;
                    var r = new RectangleF(x, y, w, 40);
                    int idx = i;
                    AddHot(r, () => { tab = idx; focus = 0; if (idx == 4) RefreshMods(); }, -1);
                    if (i == tab)
                    {
                        using (var b = new SolidBrush(Color.FromArgb(235, 12, 22, 34))) FillSlanted(g, b, r, 10);
                        using (var p = new Pen(Color.FromArgb(120, Yellow), 1)) DrawSlanted(g, p, r, 10);
                    }
                    else if (IsHot(r)) using (var b = new SolidBrush(Color.FromArgb(120, 12, 22, 34))) FillSlanted(g, b, r, 10);
                    var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
                    using (var t = new SolidBrush(i == tab ? Yellow : Color.White)) g.DrawString(tabs[i], f, t, r, sf);
                    x += w + 6;
                }
            using (var p = new Pen(Color.FromArgb(70, 255, 255, 255), 1)) g.DrawLine(p, 36, 127, W - 36, 127);
            // window buttons
            var close = new RectangleF(W - 52, 10, 40, 32);
            var min = new RectangleF(W - 96, 10, 40, 32);
            AddHot(close, Close, -1);
            AddHot(min, () => WindowState = FormWindowState.Minimized, -1);
            if (IsHot(close)) using (var b = new SolidBrush(Color.FromArgb(200, 200, 40, 40))) g.FillRectangle(b, close);
            if (IsHot(min)) using (var b = new SolidBrush(Color.FromArgb(90, 255, 255, 255))) g.FillRectangle(b, min);
            using (var p = new Pen(Color.White, 1.6f))
            {
                g.DrawLine(p, close.X + 14, close.Y + 10, close.Right - 14, close.Bottom - 10);
                g.DrawLine(p, close.X + 14, close.Bottom - 10, close.Right - 14, close.Y + 10);
                g.DrawLine(p, min.X + 13, min.Y + 17, min.Right - 13, min.Y + 17);
            }
            // status pill top-right (like the game's EA servers box)
            string pill = WorldCupActive ? "COPA DO MUNDO FIFA BRASIL 2014 ATIVA" : (gameOk ? "FIFA 14 · JOGO BASE" : "ESCOLHA O JOGO");
            using (var f = F(14, FontStyle.Bold))
            {
                float w = g.MeasureString(pill, f).Width + 40;
                var r = new RectangleF(W - 120 - w, 92, w, 30);
                using (var b = new SolidBrush(Color.FromArgb(200, 12, 22, 34))) FillSlanted(g, b, r, 8);
                using (var b = new SolidBrush(WorldCupActive ? Color.FromArgb(46, 170, 70) : Yellow)) g.FillEllipse(b, r.X + 14, r.Y + 11, 8, 8);
                g.DrawString(pill, f, Brushes.White, r.X + 28, r.Y + 6);
            }
        }

        static GraphicsPath Slanted(RectangleF r, float k)
        {
            var path = new GraphicsPath();
            path.AddPolygon(new[] { new PointF(r.X + k, r.Y), new PointF(r.Right, r.Y), new PointF(r.Right - k, r.Bottom), new PointF(r.X, r.Bottom) });
            return path;
        }
        static void FillSlanted(Graphics g, Brush b, RectangleF r, float k) { using (var p = Slanted(r, k)) g.FillPath(b, p); }
        static void DrawSlanted(Graphics g, Pen pen, RectangleF r, float k) { using (var p = Slanted(r, k)) g.DrawPath(pen, p); }

        // a menu tile: picture, darkened towards its text, title upper case (yellow when selected)
        void DrawTile(Graphics g, RectangleF r, Image img, string title, string subtitle, int focusIndex, Action click, float focusX = 0.5f, bool big = false)
        {
            AddHot(r, click, focusIndex);
            bool selected = focus == focusIndex || IsHot(r);
            using (var b = new SolidBrush(Panel)) g.FillRectangle(b, r);
            if (img != null) lock (artLock) DrawCover(g, img, r, selected ? 1f : 0.82f, focusX);
            using (var b = new LinearGradientBrush(r, Color.FromArgb(225, 6, 12, 20), Color.FromArgb(0, 6, 12, 20), 0f))
            {
                var blend = new Blend { Positions = new[] { 0f, 0.55f, 1f }, Factors = new[] { 0f, 0.85f, 1f } };
                b.Blend = blend;
                g.FillRectangle(b, r);
            }
            using (var f = F(big ? 38 : 26, FontStyle.Bold))
            using (var t = new SolidBrush(selected ? Yellow : Color.White))
                g.DrawString(title.ToUpperInvariant(), f, t, new RectangleF(r.X + 18, r.Y + 14, r.Width * 0.7f, r.Height - 20));
            if (!string.IsNullOrEmpty(subtitle))
            {
                float th;
                using (var f = F(big ? 38 : 26, FontStyle.Bold)) th = g.MeasureString(title.ToUpperInvariant(), f, (int)(r.Width * 0.7f)).Height;
                using (var f = F(15, FontStyle.Regular, false))
                using (var t = new SolidBrush(Color.FromArgb(225, 236, 240, 244)))
                    g.DrawString(subtitle, f, t, new RectangleF(r.X + 20, r.Y + 14 + th, r.Width * 0.62f, r.Height - th - 20));
            }
            using (var p = new Pen(selected ? Color.FromArgb(230, 255, 255, 255) : Color.FromArgb(60, 255, 255, 255), selected ? 2f : 1f))
                g.DrawRectangle(p, r.X, r.Y, r.Width, r.Height);
        }

        void DrawHome(Graphics g)
        {
            Image banner, kick, chal, p0;
            lock (artLock) { banner = artWcBanner; kick = artWcKickoff; chal = artWcChallenges; p0 = artPic0; }
            bool wc = WorldCupActive;
            var big = new RectangleF(36, 146, 760, 420);
            DrawTile(g, big, wc && banner != null ? banner : p0, "Jogar",
                gameOk ? (wc ? "FIFA 14 com a Copa do Mundo FIFA Brasil 2014.\nEnter para começar." : "FIFA 14.\nEnter para começar.")
                       : "Escolha o jogo na aba JOGO.", 0, Play, wc ? 0.35f : 0.5f, true);
            // the big yellow "play" arrow of the tile
            var playR = new RectangleF(big.X + 22, big.Bottom - 74, 220, 52);
            using (var b = new SolidBrush(gameOk && !busy ? Yellow : Color.FromArgb(120, 140, 150))) FillSlanted(g, b, playR, 12);
            using (var f = F(24, FontStyle.Bold))
            using (var t = new SolidBrush(Color.FromArgb(16, 16, 16)))
                g.DrawString(busy ? "PREPARANDO..." : "▶  JOGAR", f, t, playR, new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center });

            var r1 = new RectangleF(812, 146, 432, 204);
            DrawTile(g, r1, kick, wc ? "Copa do Mundo" : "Update",
                !updateOk ? "Escolha o update na aba JOGO (opcional): traz a Copa do Mundo FIFA Brasil 2014."
                          : (useUpdate ? "Ligado. Clique para jogar sem o update." : "Desligado. Clique para ligar."),
                1, () => { if (updateOk) { useUpdate = !useUpdate; SaveOptions(); Invalidate(); } else { tab = 1; focus = 1; } }, 0.6f);
            if (updateOk) DrawSwitch(g, new RectangleF(r1.Right - 74, r1.Y + 18, 54, 26), useUpdate);
            var r2 = new RectangleF(812, 362, 212, 204);
            DrawTile(g, r2, chal, "Jogo", gameOk ? "Pasta, PKG ou ISO" : "Escolher", 2, () => { tab = 1; focus = 0; }, 0.4f);
            var r3 = new RectangleF(1032, 362, 212, 204);
            Image logsArt; lock (artLock) logsArt = artBackground;
            DrawTile(g, r3, logsArt, "Logs", "Pasta de registros, para relatar problemas", 3, OpenLogs);
        }

        void DrawSwitch(Graphics g, RectangleF r, bool on)
        {
            using (var path = Rounded(r, r.Height / 2))
            using (var b = new SolidBrush(on ? Color.FromArgb(46, 170, 70) : Color.FromArgb(110, 120, 130))) g.FillPath(b, path);
            float d = r.Height - 6;
            g.FillEllipse(Brushes.White, on ? r.Right - d - 3 : r.X + 3, r.Y + 3, d, d);
        }

        static GraphicsPath Rounded(RectangleF r, float rad)
        {
            var p = new GraphicsPath();
            float d = rad * 2;
            p.AddArc(r.X, r.Y, d, d, 180, 90); p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90); p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure(); return p;
        }

        // the game's settings panel: header strip, rows, the yellow selection bar, description
        RectangleF DrawPanel(Graphics g, string title, RectangleF r)
        {
            using (var b = new SolidBrush(Panel)) g.FillRectangle(b, r);
            var head = new RectangleF(r.X, r.Y, r.Width, 44);
            using (var b = new SolidBrush(Color.FromArgb(235, 22, 36, 50))) g.FillRectangle(b, head);
            using (var b = new SolidBrush(Yellow)) g.FillRectangle(b, r.X, head.Bottom - 3, r.Width, 3);
            using (var f = F(22, FontStyle.Bold))
                g.DrawString(title, f, Brushes.White, head, new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center });
            return new RectangleF(r.X, head.Bottom, r.Width, r.Height - head.Height);
        }

        void DrawRows(Graphics g, string title, List<Choice> rows)
        {
            var panel = new RectangleF(180, 146, 920, 420);
            var body = DrawPanel(g, title, panel);
            float y = body.Y + 14;
            for (int i = 0; i < rows.Count; i++)
            {
                var c = rows[i];
                var r = new RectangleF(body.X + 20, y, body.Width - 40, 38);
                int idx = i;
                AddHot(r, () => { focus = idx; }, i);
                bool sel = focus == i;
                if (sel) using (var b = new SolidBrush(Yellow)) g.FillRectangle(b, r);
                else if (IsHot(r)) using (var b = new SolidBrush(Color.FromArgb(50, 255, 255, 255))) g.FillRectangle(b, r);
                Color fg = sel ? Color.FromArgb(18, 18, 18) : TextColor;
                using (var f = F(19, FontStyle.Regular, false))
                using (var t = new SolidBrush(fg))
                {
                    g.DrawString(c.Title, f, t, new RectangleF(r.X + 14, r.Y, r.Width / 2, r.Height), new StringFormat { LineAlignment = StringAlignment.Center });
                    var vr = new RectangleF(r.X + r.Width * 0.5f, r.Y, r.Width * 0.5f - 14, r.Height);
                    g.DrawString(c.Label, f, t, new RectangleF(vr.X + 46, vr.Y, vr.Width - 46, vr.Height), new StringFormat { LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap });
                }
                // ◀ ▶ arrows (clickable)
                var left = new RectangleF(r.X + r.Width * 0.5f, r.Y + 6, 18, 26);
                var right = new RectangleF(left.Right + 6, r.Y + 6, 18, 26);
                AddHot(left, () => { focus = idx; Step(c, -1); }, i);
                AddHot(right, () => { focus = idx; Step(c, 1); }, i);
                using (var b = new SolidBrush(sel ? Color.FromArgb(18, 18, 18) : Color.FromArgb(200, 236, 240, 244)))
                {
                    g.FillPolygon(b, new[] { new PointF(left.Right - 3, left.Y + 6), new PointF(left.Right - 3, left.Bottom - 6), new PointF(left.X + 3, left.Y + left.Height / 2) });
                    g.FillPolygon(b, new[] { new PointF(right.X + 3, right.Y + 6), new PointF(right.X + 3, right.Bottom - 6), new PointF(right.Right - 3, right.Y + right.Height / 2) });
                }
                y += 42;
            }
            // description of the selected row, like the game's box under the list
            if (focus < rows.Count)
            {
                var d = new RectangleF(body.X + 20, panel.Bottom - 104, body.Width - 40, 88);
                using (var b = new SolidBrush(Color.FromArgb(200, 28, 44, 60))) g.FillRectangle(b, d.X, d.Y, d.Width, 30);
                using (var f = F(17, FontStyle.Regular, false)) g.DrawString(rows[focus].Title, f, Brushes.White, d.X + 12, d.Y + 5);
                using (var f = F(15, FontStyle.Regular, false))
                using (var t = new SolidBrush(TextDim))
                    g.DrawString(rows[focus].Hint, f, t, new RectangleF(d.X + 12, d.Y + 38, d.Width - 24, 50));
            }
        }

        void DrawSources(Graphics g)
        {
            var panel = new RectangleF(110, 146, 1060, 420);
            var body = DrawPanel(g, "JOGO E UPDATE", panel);
            float y = body.Y + 20;
            DrawSourceBlock(g, ref y, body, "JOGO BASE", "Pasta do dump (escolha o eboot.bin), arquivo .pkg ou imagem .iso.",
                gamePath, gameInfo, gameOk, 0, () => PickSource(false), null);
            y += 14;
            DrawSourceBlock(g, ref y, body, "UPDATE (OPCIONAL)", "O update 1.05 traz a Copa do Mundo FIFA Brasil 2014. Sem ele o jogo roda na versão 1.00.",
                updatePath, updateInfo, updateOk, 1, () => PickSource(true),
                string.IsNullOrEmpty(updatePath) ? (Action)null : () => { updatePath = ""; updateOk = false; SaveOptions(); RefreshSources(); });
            // the update switch
            var sw = new RectangleF(body.X + 30, y + 6, 54, 26);
            if (!string.IsNullOrEmpty(updatePath))
            {
                AddHot(new RectangleF(sw.X, sw.Y, 360, 26), () => { useUpdate = !useUpdate; SaveOptions(); RefreshSources(); }, 2);
                DrawSwitch(g, sw, useUpdate);
                using (var f = F(17, FontStyle.Regular, false))
                using (var t = new SolidBrush(focus == 2 ? Yellow : TextColor))
                    g.DrawString(useUpdate ? "Jogar com o update" : "Jogar sem o update (versão 1.00)", f, t, sw.Right + 12, sw.Y + 2);
            }
            var check = new RectangleF(body.Right - 250, y + 2, 220, 34);
            AddHot(check, RefreshSources, 3);
            DrawButton(g, check, "VERIFICAR DE NOVO", focus == 3 || IsHot(check));
        }

        void DrawSourceBlock(Graphics g, ref float y, RectangleF body, string title, string help, string path, string info, bool ok, int focusIndex, Action pick, Action remove)
        {
            var r = new RectangleF(body.X + 20, y, body.Width - 40, 130);
            using (var b = new SolidBrush(Color.FromArgb(160, 28, 44, 60))) g.FillRectangle(b, r);
            using (var b = new SolidBrush(ok ? Color.FromArgb(46, 170, 70) : (string.IsNullOrEmpty(path) ? Color.FromArgb(110, 120, 130) : Color.FromArgb(210, 70, 60))))
                g.FillRectangle(b, r.X, r.Y, 5, r.Height);
            using (var f = F(21, FontStyle.Bold)) using (var t = new SolidBrush(Yellow)) g.DrawString(title, f, t, r.X + 20, r.Y + 10);
            using (var f = F(14, FontStyle.Regular, false)) using (var t = new SolidBrush(TextDim)) g.DrawString(help, f, t, r.X + 20, r.Y + 40);
            using (var f = F(16, FontStyle.Regular, false))
            {
                g.DrawString(string.IsNullOrEmpty(path) ? "—" : path, f, Brushes.White, new RectangleF(r.X + 20, r.Y + 64, r.Width - 300, 24), new StringFormat { Trimming = StringTrimming.EllipsisPath, FormatFlags = StringFormatFlags.NoWrap });
                using (var t = new SolidBrush(ok ? Color.FromArgb(120, 220, 140) : Color.FromArgb(235, 200, 200)))
                    g.DrawString(info, f, t, new RectangleF(r.X + 20, r.Y + 92, r.Width - 300, 30), new StringFormat { Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap });
            }
            var bt = new RectangleF(r.Right - 250, r.Y + 22, 230, 40);
            AddHot(bt, pick, focusIndex);
            DrawButton(g, bt, "SELECIONAR...", focus == focusIndex || IsHot(bt));
            if (remove != null)
            {
                var rm = new RectangleF(r.Right - 250, r.Y + 72, 230, 36);
                AddHot(rm, remove, -1);
                DrawButton(g, rm, "REMOVER", IsHot(rm));
            }
            y += r.Height;
        }

        void DrawButton(Graphics g, RectangleF r, string text, bool selected)
        {
            using (var b = new SolidBrush(selected ? Yellow : Color.FromArgb(230, 40, 58, 76))) FillSlanted(g, b, r, 8);
            using (var f = F(17, FontStyle.Bold))
            using (var t = new SolidBrush(selected ? Color.FromArgb(18, 18, 18) : Color.White))
                g.DrawString(text, f, t, r, new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center });
        }

        void DrawFooter(Graphics g)
        {
            // status line
            if (!string.IsNullOrEmpty(status))
            {
                var r = new RectangleF(36, 586, W - 72, 40);
                using (var b = new SolidBrush(Color.FromArgb(statusError ? 220 : 170, statusError ? 90 : 12, statusError ? 20 : 22, statusError ? 20 : 34))) g.FillRectangle(b, r);
                using (var b = new SolidBrush(statusError ? Color.FromArgb(255, 90, 80) : Yellow)) g.FillRectangle(b, r.X, r.Y, 4, r.Height);
                using (var f = F(17, FontStyle.Regular, false))
                    g.DrawString(status, f, Brushes.White, new RectangleF(r.X + 16, r.Y, r.Width - 30, r.Height), new StringFormat { LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap });
            }
            // the pad/keyboard hints on a dark strip, like the game's foot line
            using (var b = new LinearGradientBrush(new RectangleF(0, H - 76, W, 76), Color.FromArgb(150, 4, 8, 14), Color.FromArgb(245, 4, 8, 14), 90f))
                g.FillRectangle(b, 0, H - 76, W, 76);
            using (var p = new Pen(Color.FromArgb(60, 255, 255, 255))) g.DrawLine(p, 0, H - 76, W, H - 76);
            float x = 40, y = H - 58;
            var hints = new[] { new[] { "Enter", "Jogar / Selecionar" }, new[] { "◀ ▶", "Mudar" }, new[] { "Q  E", "Abas" }, new[] { "Esc", "Sair" } };
            using (var fk = F(14, FontStyle.Bold))
            using (var ft = F(16, FontStyle.Regular, false))
                foreach (var h in hints)
                {
                    float kw = g.MeasureString(h[0], fk).Width + 16;
                    var k = new RectangleF(x, y, kw, 26);
                    using (var path = Rounded(k, 6)) using (var b = new SolidBrush(Color.FromArgb(220, 30, 36, 44))) g.FillPath(b, path);
                    using (var path = Rounded(k, 6)) using (var p = new Pen(Color.FromArgb(160, 255, 255, 255))) g.DrawPath(p, path);
                    g.DrawString(h[0], fk, Brushes.White, k, new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center });
                    g.DrawString(h[1], ft, Brushes.White, k.Right + 8, y + 3);
                    x = k.Right + 8 + g.MeasureString(h[1], ft).Width + 26;
                }
            using (var f = F(13, FontStyle.Regular, false))
            using (var t = new SolidBrush(Color.FromArgb(150, 255, 255, 255)))
                g.DrawString("FIFA 14 (PS4) para PC · Beta 3 · seus próprios arquivos do jogo, nada da EA vem no pacote", f, t, W - 40, H - 30, new StringFormat { Alignment = StringAlignment.Far });
        }
    }

    // ---- where the game is: a folder, an ISO (mounted by Windows) or a backup PKG (extracted) ---
    static class Source
    {
        public static bool IsIso(string p) { return p.EndsWith(".iso", StringComparison.OrdinalIgnoreCase); }
        public static bool IsPkg(string p) { return p.EndsWith(".pkg", StringComparison.OrdinalIgnoreCase); }

        /// The folder to hand to fifa14_run.py, or null with err.
        public static string Resolve(string path, string dataDir, out string err, Action<string> progress)
        {
            err = null;
            try
            {
                if (Directory.Exists(path)) return path;
                if (!File.Exists(path)) { err = "não encontrado: " + path; return null; }
                if (IsIso(path)) return MountIso(path, out err);
                if (IsPkg(path)) return Pkg.ExtractCached(path, Path.Combine(dataDir, "pkg"), out err, progress);
                err = "formato não reconhecido (use a pasta com eboot.bin, um .pkg ou um .iso)";
            }
            catch (Exception e) { err = e.Message; }
            return null;
        }

        static string MountIso(string iso, out string err)
        {
            err = null;
            // Windows mounts the image itself; the drive letter comes back (already mounted: the same)
            string script = "$i=Get-DiskImage -ImagePath '" + iso.Replace("'", "''") + "'; if(-not $i.Attached){$i=Mount-DiskImage -ImagePath '" + iso.Replace("'", "''") +
                            "' -PassThru}; ($i|Get-Volume).DriveLetter";
            var psi = new ProcessStartInfo("powershell.exe", "-NoProfile -NonInteractive -Command \"" + script.Replace("\"", "\\\"") + "\"")
            { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true };
            string letter, error;
            using (var p = Process.Start(psi))
            {
                letter = p.StandardOutput.ReadToEnd().Trim();
                error = p.StandardError.ReadToEnd().Trim();
                p.WaitForExit();
            }
            if (letter.Length < 1) { err = "o Windows não conseguiu montar a ISO" + (error.Length > 0 ? ": " + error.Split('\n')[0] : ""); return null; }
            return letter.Substring(letter.Length - 1) + ":\\";
        }
    }

    // ---- the game's own pictures ---------------------------------------------------------------
    static class Art
    {
        public static Image LoadFile(string path)
        {
            if (!File.Exists(path)) return null;
            using (var s = new MemoryStream(File.ReadAllBytes(path))) return new Bitmap(Image.FromStream(s));
        }

        /// A picture from a BIG archive (EA): chunkzip-compressed DXT5 DDS, cached as PNG.
        public static Image FromBig(string big, string entry, string cacheDir)
        {
            string cache = Path.Combine(cacheDir, Path.GetFileNameWithoutExtension(entry) + ".png");
            if (File.Exists(cache) && File.GetLastWriteTimeUtc(cache) >= File.GetLastWriteTimeUtc(big)) return LoadFile(cache);
            byte[] data = BigEntry(big, entry);
            if (data == null) return null;
            if (data.Length > 8 && Encoding.ASCII.GetString(data, 0, 8) == "chunkzip") data = Unchunk(data);
            var bmp = DecodeDds(data);
            if (bmp == null) return null;
            bmp = CropTransparent(bmp);
            try { bmp.Save(cache, ImageFormat.Png); } catch { }
            return bmp;
        }

        static uint BE(byte[] b, int o) { return (uint)(b[o] << 24 | b[o + 1] << 16 | b[o + 2] << 8 | b[o + 3]); }

        static byte[] BigEntry(string big, string entry)
        {
            using (var f = File.OpenRead(big))
            {
                var head = new byte[16];
                f.Read(head, 0, 16);
                string magic = Encoding.ASCII.GetString(head, 0, 4);
                if (magic != "BIG4" && magic != "BIGF") return null;
                int count = (int)BE(head, 8), hdr = (int)BE(head, 12);
                var dir = new byte[Math.Max(hdr, 16) + 64];
                f.Read(dir, 0, dir.Length);
                int p = 0;
                for (int i = 0; i < count && p + 8 < dir.Length; i++)
                {
                    uint off = BE(dir, p), size = BE(dir, p + 4); p += 8;
                    int e = Array.IndexOf(dir, (byte)0, p);
                    if (e < 0) break;
                    string name = Encoding.ASCII.GetString(dir, p, e - p); p = e + 1;
                    if (!string.Equals(name, entry, StringComparison.OrdinalIgnoreCase)) continue;
                    var data = new byte[size];
                    f.Seek(off, SeekOrigin.Begin);
                    int got = 0;
                    while (got < size) { int n = f.Read(data, got, (int)size - got); if (n <= 0) break; got += n; }
                    return data;
                }
            }
            return null;
        }

        // EA chunkzip: BE version, total size, chunk size, count, alignment; each chunk's data is
        // aligned and preceded by its compressed size and type (1 = raw deflate).
        static byte[] Unchunk(byte[] d)
        {
            int total = (int)BE(d, 12), count = (int)BE(d, 20), align = (int)BE(d, 24);
            var outp = new MemoryStream(total);
            int at = 0x30;
            for (int i = 0; i < count; i++)
            {
                int n = (int)BE(d, at - 8), type = (int)BE(d, at - 4);
                if (type == 1)
                    using (var z = new System.IO.Compression.DeflateStream(new MemoryStream(d, at, n), System.IO.Compression.CompressionMode.Decompress))
                        z.CopyTo(outp);
                else outp.Write(d, at, n);
                at = (at + n + 8 + align - 1) / align * align;
            }
            var r = outp.ToArray();
            if (r.Length > total) Array.Resize(ref r, total);
            return r;
        }

        static Bitmap DecodeDds(byte[] d)
        {
            if (d.Length < 128 || Encoding.ASCII.GetString(d, 0, 4) != "DDS ") return null;
            int h = BitConverter.ToInt32(d, 12), w = BitConverter.ToInt32(d, 16);
            string four = Encoding.ASCII.GetString(d, 84, 4);
            bool dxt1 = four == "DXT1";
            if (!dxt1 && four != "DXT5") return null;
            var px = new int[w * h];
            int p = 128, block = dxt1 ? 8 : 16;
            var col = new int[4]; var alp = new int[8];
            for (int by = 0; by < h; by += 4)
                for (int bx = 0; bx < w; bx += 4)
                {
                    if (p + block > d.Length) break;
                    ulong abits = 0;
                    if (!dxt1)
                    {
                        int a0 = d[p], a1 = d[p + 1];
                        for (int i = 0; i < 6; i++) abits |= (ulong)d[p + 2 + i] << (8 * i);
                        alp[0] = a0; alp[1] = a1;
                        if (a0 > a1) for (int i = 0; i < 6; i++) alp[2 + i] = ((6 - i) * a0 + (i + 1) * a1) / 7;
                        else { for (int i = 0; i < 4; i++) alp[2 + i] = ((4 - i) * a0 + (i + 1) * a1) / 5; alp[6] = 0; alp[7] = 255; }
                    }
                    int c = p + (dxt1 ? 0 : 8);
                    int c0 = d[c] | d[c + 1] << 8, c1 = d[c + 2] | d[c + 3] << 8;
                    uint bits = BitConverter.ToUInt32(d, c + 4);
                    int r0 = (c0 >> 11 & 31) * 255 / 31, g0 = (c0 >> 5 & 63) * 255 / 63, b0 = (c0 & 31) * 255 / 31;
                    int r1 = (c1 >> 11 & 31) * 255 / 31, g1 = (c1 >> 5 & 63) * 255 / 63, b1 = (c1 & 31) * 255 / 31;
                    col[0] = r0 << 16 | g0 << 8 | b0; col[1] = r1 << 16 | g1 << 8 | b1;
                    if (!dxt1 || c0 > c1)
                    {
                        col[2] = ((2 * r0 + r1) / 3) << 16 | ((2 * g0 + g1) / 3) << 8 | ((2 * b0 + b1) / 3);
                        col[3] = ((r0 + 2 * r1) / 3) << 16 | ((g0 + 2 * g1) / 3) << 8 | ((b0 + 2 * b1) / 3);
                    }
                    else { col[2] = ((r0 + r1) / 2) << 16 | ((g0 + g1) / 2) << 8 | ((b0 + b1) / 2); col[3] = 0; }
                    for (int i = 0; i < 16; i++)
                    {
                        int x = bx + (i & 3), y = by + (i >> 2);
                        if (x >= w || y >= h) continue;
                        int ci = (int)(bits >> (2 * i) & 3);
                        int a = dxt1 ? (c0 <= c1 && ci == 3 ? 0 : 255) : alp[(int)(abits >> (3 * i) & 7)];
                        px[y * w + x] = a << 24 | col[ci];
                    }
                    p += block;
                }
            var bmp = new Bitmap(w, h, PixelFormat.Format32bppArgb);
            var bd = bmp.LockBits(new Rectangle(0, 0, w, h), ImageLockMode.WriteOnly, PixelFormat.Format32bppArgb);
            Marshal.Copy(px, 0, bd.Scan0, px.Length);
            bmp.UnlockBits(bd);
            return bmp;
        }

        // The menu tiles sit in a power-of-two texture: keep the part with pictures in it.
        static Bitmap CropTransparent(Bitmap b)
        {
            int w = b.Width, h = b.Height;
            var bd = b.LockBits(new Rectangle(0, 0, w, h), ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
            var px = new int[w * h];
            Marshal.Copy(bd.Scan0, px, 0, px.Length);
            b.UnlockBits(bd);
            int maxX = 0, maxY = 0;
            for (int y = 0; y < h; y++)
                for (int x = 0; x < w; x++)
                    if ((px[y * w + x] >> 24 & 255) > 8) { if (x > maxX) maxX = x; if (y > maxY) maxY = y; }
            if (maxX < 16 || maxY < 16 || (maxX == w - 1 && maxY == h - 1)) return b;
            return b.Clone(new Rectangle(0, 0, maxX + 1, maxY + 1), PixelFormat.Format32bppArgb);
        }
    }
}
