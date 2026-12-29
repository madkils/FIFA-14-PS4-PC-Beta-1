// FIFA 14 PC launcher: the keyboard keys window (launcher tab CONTROLES).
// The game's controls (src/runtime_pad.c) read "key.<input>=<SDL key name>" lines from bbport.ini
// (BB_CONFIG, set by scripts/fifa14_run.py to <package>\bbport.ini). This window lists every PS4
// input with its key; a double click (or Enter) waits for the new key. Only keys that differ from
// the defaults are written; every other line of bbport.ini (the in-game menu's settings) is kept.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace Fifa14Launcher
{
    // A window that sees every key first (Tab, Esc, Alt included) while a key is awaited.
    class KeyForm : Form
    {
        public Func<Keys, bool> KeyHook;
        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            if (KeyHook != null && KeyHook(keyData & Keys.KeyCode)) return true;
            return base.ProcessCmdKey(ref msg, keyData);
        }
    }

    static class Teclado
    {
        // input name in runtime_pad.c, what it is, default key (SDL name)
        public static readonly string[][] Inputs =
        {
            new[] { "cross", "X (passe / confirmar)", "Space" },
            new[] { "circle", "Bola (chute / voltar)", "Left Shift" },
            new[] { "square", "Quadrado (chute)", "E" },
            new[] { "triangle", "Triângulo (lançamento)", "Q" },
            new[] { "l1", "L1", "1" },
            new[] { "r1", "R1", "3" },
            new[] { "l2", "L2", "R" },
            new[] { "r2", "R2 (correr)", "F" },
            new[] { "l3", "L3", "Z" },
            new[] { "r3", "R3", "C" },
            new[] { "options", "Options (pausa)", "Return" },
            new[] { "touchpad", "Touchpad", "Tab" },
            new[] { "touchpad_right", "Touchpad (lado direito)", "Backspace" },
            new[] { "up", "Direcional: cima", "I" },
            new[] { "down", "Direcional: baixo", "K" },
            new[] { "left", "Direcional: esquerda", "J" },
            new[] { "right", "Direcional: direita", "L" },
            new[] { "move_up", "Analógico esquerdo: cima", "W" },
            new[] { "move_down", "Analógico esquerdo: baixo", "S" },
            new[] { "move_left", "Analógico esquerdo: esquerda", "A" },
            new[] { "move_right", "Analógico esquerdo: direita", "D" },
            new[] { "look_up", "Analógico direito: cima", "Up" },
            new[] { "look_down", "Analógico direito: baixo", "Down" },
            new[] { "look_left", "Analógico direito: esquerda", "Left" },
            new[] { "look_right", "Analógico direito: direita", "Right" },
        };

        [DllImport("user32.dll")] static extern short GetKeyState(int vk);
        static bool Down(int vk) { return (GetKeyState(vk) & 0x8000) != 0; }

        // A key of the KeyDown event as SDL names it (SDL_GetScancodeFromName); null = not usable.
        public static string SdlName(Keys k)
        {
            if (k >= Keys.A && k <= Keys.Z) return ((char)('A' + (k - Keys.A))).ToString();
            if (k >= Keys.D0 && k <= Keys.D9) return ((char)('0' + (k - Keys.D0))).ToString();
            if (k >= Keys.NumPad0 && k <= Keys.NumPad9) return "Keypad " + (char)('0' + (k - Keys.NumPad0));
            if (k >= Keys.F1 && k <= Keys.F12) return "F" + (1 + (k - Keys.F1));
            switch (k)
            {
                case Keys.Space: return "Space";
                case Keys.Return: return "Return";
                case Keys.Tab: return "Tab";
                case Keys.Back: return "Backspace";
                case Keys.ShiftKey: return Down(0xA1) ? "Right Shift" : "Left Shift";
                case Keys.ControlKey: return Down(0xA3) ? "Right Ctrl" : "Left Ctrl";
                case Keys.Menu: return Down(0xA5) ? "Right Alt" : "Left Alt";
                case Keys.LShiftKey: return "Left Shift";
                case Keys.RShiftKey: return "Right Shift";
                case Keys.LControlKey: return "Left Ctrl";
                case Keys.RControlKey: return "Right Ctrl";
                case Keys.Up: return "Up";
                case Keys.Down: return "Down";
                case Keys.Left: return "Left";
                case Keys.Right: return "Right";
                case Keys.Delete: return "Delete";
                case Keys.Home: return "Home";
                case Keys.End: return "End";
                case Keys.PageUp: return "PageUp";
                case Keys.PageDown: return "PageDown";
                case Keys.CapsLock: return "CapsLock";
                case Keys.Oemcomma: return ",";
                case Keys.OemPeriod: return ".";
                case Keys.OemMinus: return "-";
                case Keys.Oemplus: return "=";
                case Keys.OemOpenBrackets: return "[";
                case Keys.OemCloseBrackets: return "]";
                case Keys.OemPipe: return "\\";
                case Keys.OemSemicolon: return ";";
                case Keys.OemQuotes: return "'";
                case Keys.OemQuestion: return "/";
                case Keys.Oemtilde: return "`";
                case Keys.Add: return "Keypad +";
                case Keys.Subtract: return "Keypad -";
                case Keys.Multiply: return "Keypad *";
                case Keys.Divide: return "Keypad /";
                case Keys.Decimal: return "Keypad .";
            }
            return null; // Escape (cancels), Insert (opens the port's menu in the game) and the rest
        }

        // How a key is shown: SDL names in Portuguese where it matters.
        public static string Show(string sdl)
        {
            switch (sdl)
            {
                case "": return "(nenhuma)";
                case "Space": return "Espaço";
                case "Return": return "Enter";
                case "Left Shift": return "Shift esquerdo";
                case "Right Shift": return "Shift direito";
                case "Left Ctrl": return "Ctrl esquerdo";
                case "Right Ctrl": return "Ctrl direito";
                case "Left Alt": return "Alt";
                case "Right Alt": return "Alt Gr";
                case "Up": return "Seta para cima";
                case "Down": return "Seta para baixo";
                case "Left": return "Seta esquerda";
                case "Right": return "Seta direita";
                case "Delete": return "Delete";
                case "CapsLock": return "Caps Lock";
            }
            return sdl.StartsWith("Keypad ") ? "Teclado numérico " + sdl.Substring(7) : sdl;
        }

        // The keys in bbport.ini now (first key of each line; defaults for the rest).
        public static Dictionary<string, string> Load(string ini)
        {
            var keys = Inputs.ToDictionary(i => i[0], i => i[2]);
            if (!File.Exists(ini)) return keys;
            foreach (var raw in File.ReadAllLines(ini))
            {
                var line = raw.Trim();
                if (!line.StartsWith("key.")) continue;
                int eq = line.IndexOf('=');
                if (eq < 0) continue;
                string input = line.Substring(4, eq - 4).Trim();
                if (!keys.ContainsKey(input)) continue;
                keys[input] = line.Substring(eq + 1).Split(',')[0].Trim();
            }
            return keys;
        }

        public static void Save(string ini, Dictionary<string, string> keys)
        {
            var lines = File.Exists(ini) ? File.ReadAllLines(ini).Where(l => !l.Trim().StartsWith("key.")).ToList()
                                         : new List<string> { "# bbport settings (in-game menu: Insert / L3+R3)" };
            foreach (var i in Inputs)
                if (keys[i[0]] != i[2]) lines.Add("key." + i[0] + "=" + keys[i[0]]);
            string tmp = ini + ".tmp";
            File.WriteAllText(tmp, string.Join("\n", lines) + "\n", new UTF8Encoding(false));
            if (File.Exists(ini)) File.Replace(tmp, ini, null); else File.Move(tmp, ini);
        }

        // The window. Returns true when the keys were saved.
        public static bool Edit(IWin32Window owner, string ini)
        {
            var keys = Load(ini);
            string waiting = null;
            var dark = Color.FromArgb(14, 24, 34);
            var yellow = Color.FromArgb(245, 209, 26);
            using (var f = new KeyForm { Text = "Teclas do teclado", FormBorderStyle = FormBorderStyle.FixedDialog,
                                      StartPosition = FormStartPosition.CenterParent, MinimizeBox = false, MaximizeBox = false,
                                      ClientSize = new Size(560, 640), BackColor = dark })
            {
                var help = new Label { Left = 14, Top = 10, Width = 532, Height = 40, ForeColor = Color.White,
                                       Text = "Clique duas vezes num botão (ou Enter) e aperte a tecla nova. Esc cancela. " +
                                              "O controle continua funcionando junto com o teclado." };
                var list = new ListView { Left = 14, Top = 54, Width = 532, Height = 520, View = View.Details, FullRowSelect = true,
                                          MultiSelect = false, HideSelection = false, HeaderStyle = ColumnHeaderStyle.Nonclickable,
                                          BackColor = Color.FromArgb(24, 38, 52), ForeColor = Color.White, Font = new Font("Segoe UI", 10f) };
                list.Columns.Add("Botão do PS4", 300);
                list.Columns.Add("Tecla", 210);
                foreach (var i in Inputs) list.Items.Add(new ListViewItem(new[] { i[1], Show(keys[i[0]]) }) { Tag = i[0] });
                var reset = new Button { Text = "Restaurar padrão", Left = 14, Top = 590, Width = 140, Height = 32, ForeColor = Color.White };
                var ok = new Button { Text = "Salvar", Left = 366, Top = 590, Width = 86, Height = 32, BackColor = yellow };
                var cancel = new Button { Text = "Cancelar", Left = 460, Top = 590, Width = 86, Height = 32, ForeColor = Color.White,
                                          DialogResult = DialogResult.Cancel };
                Action refresh = () =>
                {
                    foreach (ListViewItem it in list.Items)
                    {
                        string input = (string)it.Tag;
                        it.SubItems[1].Text = input == waiting ? "aperte a tecla..." : Show(keys[input]);
                        it.ForeColor = input == waiting ? yellow : Color.White;
                    }
                };
                Action start = () =>
                {
                    if (list.SelectedItems.Count == 0) return;
                    waiting = (string)list.SelectedItems[0].Tag;
                    refresh();
                };
                list.ItemActivate += (s, e) => start();
                f.KeyHook = code =>
                {
                    if (waiting == null) return false;
                    if (code == Keys.Escape) { waiting = null; refresh(); return true; }
                    string name = SdlName(code);
                    if (name == null) { help.Text = "Essa tecla não pode ser usada (Insert abre o menu do port). Escolha outra."; return true; }
                    // a key belongs to one input: the one that had it gets the key this input had
                    string old = keys[waiting];
                    foreach (var other in keys.Keys.ToList())
                        if (other != waiting && keys[other] == name) keys[other] = old;
                    keys[waiting] = name;
                    waiting = null;
                    help.Text = "Clique duas vezes num botão (ou Enter) e aperte a tecla nova. Esc cancela.";
                    refresh();
                    return true;
                };
                reset.Click += (s, e) => { foreach (var i in Inputs) keys[i[0]] = i[2]; waiting = null; refresh(); };
                ok.Click += (s, e) =>
                {
                    try { Save(ini, keys); f.DialogResult = DialogResult.OK; }
                    catch (Exception ex) { MessageBox.Show(f, "Não foi possível salvar: " + ex.Message, "Teclas"); }
                };
                f.Controls.AddRange(new Control[] { help, list, reset, ok, cancel });
                f.CancelButton = cancel;
                return f.ShowDialog(owner) == DialogResult.OK;
            }
        }
    }
}
