# fifa14: small launcher (Windows Forms). Options are saved in fifa14-launcher.ini next to the
# repository root and passed to scripts/windows/run-fifa14.sh as environment variables.
#   powershell -ExecutionPolicy Bypass -File launcher\fifa14-launcher.ps1 [-SelfTest]
param([switch]$SelfTest)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$repo = Split-Path -Parent $PSScriptRoot
$iniPath = Join-Path $repo 'fifa14-launcher.ini'
$msys = if ($env:MSYS2_ROOT) { $env:MSYS2_ROOT } else { 'C:\msys64' }
$bash = Join-Path $msys 'usr\bin\bash.exe'

# ---- saved options ----
$opt = @{ tela = 'cheia'; janela = '1600x900'; versao = 'base'; fps = '60'; render = '1920x1080'; aa = '2'; estadio = ''; bola = '' }
if (Test-Path $iniPath) {
    foreach ($line in Get-Content $iniPath) {
        if ($line -match '^\s*([a-z]+)\s*=\s*(.+?)\s*$' -and $opt.ContainsKey($Matches[1])) { $opt[$Matches[1]] = $Matches[2] }
    }
}
function Save-Options {
    $lines = foreach ($k in ($opt.Keys | Sort-Object)) { "$k=$($opt[$k])" }
    Set-Content -Path $iniPath -Value $lines -Encoding ascii
}

# ---- window ----
$form = New-Object System.Windows.Forms.Form
$form.Text = 'FIFA 14 - Launcher'
$form.ClientSize = New-Object System.Drawing.Size(440, 524)
$form.FormBorderStyle = 'FixedSingle'
$form.MaximizeBox = $false
$form.StartPosition = 'CenterScreen'
$form.Font = New-Object System.Drawing.Font('Segoe UI', 9.5)

function Add-Label([string]$text, [int]$y, [bool]$bold = $false) {
    $l = New-Object System.Windows.Forms.Label
    $l.Text = $text; $l.AutoSize = $true; $l.Location = New-Object System.Drawing.Point(18, $y)
    if ($bold) { $l.Font = New-Object System.Drawing.Font('Segoe UI', 9.5, [System.Drawing.FontStyle]::Bold) }
    $form.Controls.Add($l); $l
}
function Add-Combo([int]$y, [string[]]$items, [int]$selected) {
    $c = New-Object System.Windows.Forms.ComboBox
    $c.DropDownStyle = 'DropDownList'; $c.Location = New-Object System.Drawing.Point(150, $y)
    $c.Width = 270; [void]$c.Items.AddRange($items); $c.SelectedIndex = $selected
    $form.Controls.Add($c); $c
}

$title = Add-Label 'FIFA 14 (PS4) para PC' 14 $true
$title.Font = New-Object System.Drawing.Font('Segoe UI', 13, [System.Drawing.FontStyle]::Bold)

[void](Add-Label 'Modo de tela' 62)
$telaValues = @('cheia', 'janela')
$tela = Add-Combo 58 @('Tela cheia', 'Janela') ([Math]::Max(0, [Array]::IndexOf($telaValues, $opt.tela)))

[void](Add-Label 'Tamanho da janela' 100)
$sizes = @('1280x720', '1600x900', '1920x1080', '2560x1440', '3840x2160')
$janela = Add-Combo 96 $sizes ([Math]::Max(0, [Array]::IndexOf($sizes, $opt.janela)))

[void](Add-Label 'Versao do jogo' 138)
$versaoValues = @('base', 'update')
$versao = Add-Combo 134 @('Jogo base 1.00', 'Update 1.05 - Copa do Mundo') ([Math]::Max(0, [Array]::IndexOf($versaoValues, $opt.versao)))

# The game itself renders at this size (BB_FIFA_RES); the picture is then fitted to the screen.
[void](Add-Label 'Resolucao do jogo' 176)
$renderValues = @('1920x1080', '2560x1440', '3840x2160')
$render = Add-Combo 172 @('1920 x 1080 (padrao)', '2560 x 1440 (mais nitido, experimental)', '3840 x 2160 / 4K (experimental, placa forte)') ([Math]::Max(0, [Array]::IndexOf($renderValues, $opt.render)))

# The game's own multisampling (BB_FIFA_MSAA); the PS4 uses 2x.
[void](Add-Label 'Antisserrilhamento' 214)
$aaValues = @('2', '4')
$aa = Add-Combo 210 @('MSAA 2x (igual ao PS4)', 'MSAA 4x (bordas mais lisas)') ([Math]::Max(0, [Array]::IndexOf($aaValues, $opt.aa)))

# Every match in this stadium / with this ball (also the World Cup mode, which otherwise only
# has the Maracana and the Brazuca). Ids and names: fifa14-assets.tsv.
$stadiumValues = @(''); $stadiumNames = @('Padrao do jogo')
$ballValues = @(''); $ballNames = @('Padrao do jogo')
$assetsPath = Join-Path $PSScriptRoot 'fifa14-assets.tsv'
if (Test-Path $assetsPath) {
    foreach ($line in [System.IO.File]::ReadAllLines($assetsPath, [System.Text.Encoding]::UTF8)) {
        $f = $line -split "`t"
        if ($f.Count -lt 3) { continue }
        if ($f[0] -eq 'stadium') { $stadiumValues += $f[1]; $stadiumNames += $f[2] }
        elseif ($f[0] -eq 'ball') { $ballValues += $f[1]; $ballNames += $f[2] }
    }
}
[void](Add-Label 'Estadio (todas)' 252)
$stadium = Add-Combo 248 $stadiumNames ([Math]::Max(0, [Array]::IndexOf($stadiumValues, $opt.estadio)))
[void](Add-Label 'Bola (todas)' 290)
$ball = Add-Combo 286 $ballNames ([Math]::Max(0, [Array]::IndexOf($ballValues, $opt.bola)))

[void](Add-Label 'Taxa de quadros' 328)
$fpsValues = @('60', '120', 'livre')
$fps = Add-Combo 324 @('60 FPS (padrao)', '120 Hz (experimental)', 'Sem limite (experimental)') ([Math]::Max(0, [Array]::IndexOf($fpsValues, $opt.fps)))

$hint = Add-Label "Dentro do jogo: Insert (ou L3+R3) abre o menu (idioma, nitidez, controles).`nTeclado: Espaco = X. Estadio/Bola valem para todas as partidas, ate a Copa." 366
$hint.ForeColor = [System.Drawing.Color]::DimGray

$status = Add-Label '' 414
$status.ForeColor = [System.Drawing.Color]::Firebrick

$play = New-Object System.Windows.Forms.Button
$play.Text = 'Jogar'; $play.Size = New-Object System.Drawing.Size(250, 52)
$play.Location = New-Object System.Drawing.Point(18, 452)
$play.Font = New-Object System.Drawing.Font('Segoe UI', 13, [System.Drawing.FontStyle]::Bold)
$form.Controls.Add($play); $form.AcceptButton = $play

$logs = New-Object System.Windows.Forms.Button
$logs.Text = 'Abrir pasta de logs'; $logs.Size = New-Object System.Drawing.Size(142, 52)
$logs.Location = New-Object System.Drawing.Point(278, 452)
$form.Controls.Add($logs)

$tela.Add_SelectedIndexChanged({ $janela.Enabled = ($tela.SelectedIndex -eq 1) })
$janela.Enabled = ($tela.SelectedIndex -eq 1)

function Read-Options {
    $opt.tela = $telaValues[$tela.SelectedIndex]
    $opt.janela = $sizes[$janela.SelectedIndex]
    $opt.versao = $versaoValues[$versao.SelectedIndex]
    $opt.fps = $fpsValues[$fps.SelectedIndex]
    $opt.render = $renderValues[$render.SelectedIndex]
    $opt.aa = $aaValues[$aa.SelectedIndex]
    $opt.estadio = $stadiumValues[$stadium.SelectedIndex]
    $opt.bola = $ballValues[$ball.SelectedIndex]
}

$logs.Add_Click({
    $dir = Join-Path $repo $(if ($versaoValues[$versao.SelectedIndex] -eq 'update') { 'out\fifa14-update' } else { 'out\fifa14' })
    if (-not (Test-Path $dir)) { $dir = Join-Path $repo 'out' }
    if (Test-Path $dir) { Start-Process explorer.exe $dir } else { $status.Text = 'Ainda nao ha logs.' }
})

$play.Add_Click({
    Read-Options; Save-Options
    if (Get-Process sacredfire-game -ErrorAction SilentlyContinue) { $status.Text = 'O jogo ja esta aberto.'; return }
    if (-not (Test-Path $bash)) { $status.Text = "MSYS2 nao encontrado em $msys."; return }
    $env:MSYSTEM = 'CLANG64'; $env:CHERE_INVOKING = '1'
    foreach ($v in 'BB_FULLSCREEN', 'BB_WINDOW_SIZE', 'BB_FIFA_UPDATE', 'BB_FIFA_RES', 'BB_FIFA_MSAA', 'BB_FIFA_STADIUM', 'BB_FIFA_BALL', 'BB_VBLANK_HZ', 'BB_LOG', 'BB_TIMEOUT', 'BB_PAD_FILE') { Remove-Item "Env:$v" -ErrorAction SilentlyContinue }
    if ($opt.tela -eq 'cheia') { $env:BB_FULLSCREEN = '1' } else { $env:BB_FULLSCREEN = '0'; $env:BB_WINDOW_SIZE = $opt.janela }
    if ($opt.versao -eq 'update') { $env:BB_FIFA_UPDATE = '1' }
    if ($opt.render -ne '1920x1080') { $env:BB_FIFA_RES = $opt.render }
    if ($opt.aa -ne '2') { $env:BB_FIFA_MSAA = $opt.aa }
    if ($opt.estadio) { $env:BB_FIFA_STADIUM = $opt.estadio }
    if ($opt.bola) { $env:BB_FIFA_BALL = $opt.bola }
    if ($opt.fps -eq '120') { $env:BB_VBLANK_HZ = '120' } elseif ($opt.fps -eq 'livre') { $env:BB_VBLANK_HZ = '480' }
    $status.ForeColor = [System.Drawing.Color]::DimGray
    $status.Text = 'Iniciando o jogo...'
    $game = Start-Process $bash -WorkingDirectory $repo -PassThru -WindowStyle Hidden -ArgumentList '-lc', '"bash scripts/windows/run-fifa14.sh"'
    $form.WindowState = 'Minimized'
    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 1000
    $timer.Add_Tick({
        if ($game.HasExited) {
            $timer.Stop()
            $form.WindowState = 'Normal'; $form.Activate()
            # run-fifa14.sh: 0 = closed normally, 142 = time limit; anything else is a failure.
            if ($game.ExitCode -eq 0) { $status.ForeColor = [System.Drawing.Color]::DimGray; $status.Text = 'Jogo encerrado.' }
            else { $status.ForeColor = [System.Drawing.Color]::Firebrick; $status.Text = "O jogo fechou com erro (codigo $($game.ExitCode)). Veja a pasta de logs." }
        }
    }.GetNewClosure())
    $timer.Start()
})

$form.Add_FormClosing({ Read-Options; Save-Options })

if ($SelfTest) { "launcher ok: $($form.Controls.Count) controls, repo $repo, bash $(Test-Path $bash)"; exit 0 }
[void]$form.ShowDialog()
