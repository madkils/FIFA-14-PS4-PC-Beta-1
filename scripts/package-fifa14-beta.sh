#!/usr/bin/env bash
# fifa14: the Beta package for Windows (no MSYS2 needed to play):
#   bash scripts/package-fifa14-beta.sh [Beta name, default Beta1]
#   -> out/beta/FIFA14-PC-<name>/ and out/beta/FIFA14-PC-<name>.zip (+ .sha256)
# Staged: FIFA14.exe (launcher/fifa14, built with the C# compiler of Windows), bin/ (the game
# executable stripped, and the DLLs it needs that are not part of Windows: SDL3, libc++, Zydis,
# xxHash, winpthread, iconv), python/ (the official embeddable Python, pinned below), scripts/,
# tools/gen_import_names.py, share/aerolib.inl, launcher/fifa14-assets.tsv, LEIA-ME.txt, LICENSE.
# Never staged: game files, pictures from the game, saves, the developer's fifa14-launcher.ini.
# Build the game first: scripts/windows/build-msys2.sh.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
name=${1:-Beta1}
clang=/c/msys64/clang64/bin
exe=out/msys2/bin/sacredfire-game.exe
py_zip=out/beta-downloads/python-3.12.10-embed-amd64.zip
py_sha=4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3
[[ -f $exe ]] || { echo "package: build the game first (scripts/windows/build-msys2.sh)" >&2; exit 1; }
if [[ ! -f $py_zip ]]; then
    mkdir -p "$(dirname "$py_zip")"
    curl -sSfL -o "$py_zip" https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip
fi
echo "$py_sha *$py_zip" | sha256sum -c --quiet - || { echo "package: $py_zip has the wrong checksum" >&2; exit 1; }

# BB_PACKAGE_DIR: build in another folder (e.g. while the usual one is in use by a test run);
# the zip keeps the FIFA14-PC-<name> top folder either way.
stage=${BB_PACKAGE_DIR:-out/beta}/FIFA14-PC-$name
rm -rf "$stage" "out/beta/FIFA14-PC-$name.zip"
mkdir -p "$stage/bin" "$stage/python" "$stage/scripts" "$stage/tools" "$stage/share" "$stage/launcher"

# launcher
cmd //c "$(cygpath -w launcher/fifa14/build.cmd)" "$(cygpath -w "$stage/FIFA14.exe")" >/dev/null
# the game and its DLLs (imports read from each PE; Windows' own DLLs and vulkan-1 stay out)
"$clang/llvm-strip" --strip-debug -o "$stage/bin/sacredfire-game.exe" "$exe"
declare -A seen
resolve() {
    local dll
    for dll in $("$clang/llvm-readobj" --coff-imports "$1" | sed -n 's/^ *Name: //p'); do
        [[ -f $clang/$dll && -z ${seen[$dll]:-} && ${dll,,} != vulkan-1.dll ]] || continue
        seen[$dll]=1
        cp "$clang/$dll" "$stage/bin/$dll"
        resolve "$clang/$dll"
    done
}
resolve "$exe"
echo "package: bin/ $(ls "$stage/bin" | tr '\n' ' ')"
# Python: the official embeddable package; its ._pth is the whole import path
(cd "$stage/python" && unzip -q "$OLDPWD/$py_zip")
pth=$(ls "$stage"/python/python*._pth)
printf 'python312.zip\n.\n..\\scripts\n..\\tools\n' > "$pth"
cp scripts/*.py "$stage/scripts/"
rm -f "$stage/scripts/package-"*
cp tools/gen_import_names.py "$stage/tools/"
# Online: the online server (for whoever hosts: hospedar-servidor.cmd) and the certificate files
# both sides need (the game trusts our CA, fifa14_online_patch.py; the server presents its leaf).
cp tools/ufc3_server.py tools/ufc3_auth.py tools/ufc3_games.py tools/blaze_tdf.py tools/fifa14_games.py \
   tools/fifa14_presence.py tools/fifa14_fut.py tools/fifa14_fut_packs.py "$stage/tools/"
mkdir -p "$stage/tools/fifa14-online/web"
[[ -f tools/fifa14-online/ea_otg3_ca_modulus.bin ]] && cp tools/fifa14-online/ea_otg3_ca_modulus.bin "$stage/tools/fifa14-online/"
cp tools/fifa14-online/our_ca_modulus.bin \
   tools/fifa14-online/leaf_cert.pem tools/fifa14-online/leaf_key.pem "$stage/tools/fifa14-online/"
cp tools/fifa14-online/web/* "$stage/tools/fifa14-online/web/"
cp launcher/fifa14/hospedar-servidor.cmd "$stage/hospedar-servidor.cmd"
cp launcher/fifa14/teste-graficos.cmd "$stage/teste-graficos.cmd"
# mod recipes (built from the player's own game when a mod asks for them; no game data ships)
mkdir -p "$stage/tools/fifa14-mods" "$stage/mods"
cp tools/fifa14-mods/placar_laliga.py tools/fifa14-mods/dxt5.py tools/fifa14-mods/lendas_ut.py \
   "$stage/tools/fifa14-mods/"
# Legends in Ultimate Team (on by default): only the recipe ships; data/db/cards_ng_db.db is built
# from the player's own game the first time (never ship the one built here from our dump).
mkdir -p "$stage/mods/lendas-ut"
cp mods/lendas-ut/LEIA-ME.txt mods/lendas-ut/nome.txt mods/lendas-ut/receita.txt "$stage/mods/lendas-ut/"
# ... and a copy the runner installs once into mods (fifa14_run.py install_default_mods): the
# launcher's update copies everything but mods, so players updating from Beta 2 get it too.
mkdir -p "$stage/launcher/mods-padrao"
cp -r "$stage/mods/lendas-ut" "$stage/launcher/mods-padrao/"
cp share/aerolib.inl "$stage/share/"
cp launcher/fifa14-assets.tsv "$stage/launcher/"
cp LICENSE "$stage/LICENSE.txt"
cp launcher/fifa14/LEIA-ME.txt "$stage/LEIA-ME.txt"
cp launcher/fifa14/AVISO-ANTIVIRUS.txt "$stage/AVISO-ANTIVIRUS.txt"
cp launcher/fifa14/COMO-FAZER-MODS.txt "$stage/COMO-FAZER-MODS.txt"
cp launcher/fifa14/COMO-JOGAR-ONLINE.txt "$stage/COMO-JOGAR-ONLINE.txt"
{ git describe --always --dirty 2>/dev/null || echo fonte; } > "$stage/VERSION.txt"
# Port updates (launcher/fifa14/Updater.cs): the release name the launcher compares with the
# GitHub releases (publish the zip + .sha256 under a tag with the same number, e.g. beta-2).
echo "$name" > "$stage/RELEASE.txt"
cp launcher/fifa14/atualizacao.txt "$stage/atualizacao.txt"
# zip (PowerShell's own, nothing to install)
win_stage=$(cygpath -w "$stage"); win_zip=$(cygpath -w "out/beta/FIFA14-PC-$name.zip")
powershell -NoProfile -Command "Compress-Archive -Path '$win_stage' -DestinationPath '$win_zip' -CompressionLevel Optimal"
(cd out/beta && sha256sum "FIFA14-PC-$name.zip" > "FIFA14-PC-$name.zip.sha256")
du -sh "$stage" "out/beta/FIFA14-PC-$name.zip"
