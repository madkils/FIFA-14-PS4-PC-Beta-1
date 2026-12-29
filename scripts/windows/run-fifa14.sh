#!/usr/bin/env bash
# fifa14: prepare and run FIFA 14 with the MSYS2 build (scripts/windows/build-msys2.sh).
#   C:\msys64\usr\bin\bash.exe -lc "cd '<repo>' && bash scripts/windows/run-fifa14.sh"
# Env: BB_GAME_DIR (default E:/games ps4/CUSA00111-port), BB_TIMEOUT seconds (0 = none),
# BB_LOG (default out/fifa14/run-<time>.log). Extra arguments go to the game executable.
set -euo pipefail
cd -- "$(dirname -- "$0")/../.."
export MSYSTEM=CLANG64
export PATH="/clang64/bin:/usr/bin:$PATH"   # SDL3, vulkan-1, libc++ ... DLLs
game=${BB_GAME_DIR:-"/e/games ps4/CUSA00111-port"}
out=out/fifa14
data=out/fifa14-data
# The game's update is optional (BB_FIFA_UPDATE=1): its own run folder (base files hard-linked,
# the update's files over them), prepared image and saves, so the base game stays as it was.
if [[ ${BB_FIFA_UPDATE:-0} == 1 ]]; then
    update=${BB_FIFA_UPDATE_DIR:-"/e/games ps4/CUSA00111-patch0"}
    base=$game
    game=${BB_GAME_DIR:-"/e/games ps4/CUSA00111-port"}-update
    [[ -f $update/eboot.bin ]] || { echo "run-fifa14: no update in $update" >&2; exit 2; }
    # Rebuilt when any file of the update folder is newer than the last build (files added to
    # an incomplete dump later, e.g. data_worldcup.big, are picked up).
    if [[ ! -f $game/.update-built || -n $(find "$update" -type f -newer "$game/.update-built" -print -quit) ]]; then
        python scripts/fifa14_update_dir.py "$base" "$update" "$game"
        touch "$game/.update-built"
    fi
    [[ -f $game/data_worldcup.big ]] || echo "run-fifa14: WARNING: the update has no data_worldcup.big (incomplete dump): it stays on the loading screen" >&2
    # Every stadium of the port's list gets a record in the World Cup database (a copy of
    # data_worldcup.big in the run folder; the dump is not touched): without one, a match set up
    # from the World Cup menus in that stadium draws nothing but the players.
    if [[ -f $game/data_worldcup.big ]]; then
        python scripts/fifa14_wc_stadiums.py "$game" launcher/fifa14-assets.tsv \
            || echo "run-fifa14: WARNING: World Cup stadium records not added" >&2
    fi
    # Experimental (off: no effect yet): the game's own stadium list (match settings) in the World Cup
    # too (BB_FIFA_UI_STADIUMS=0: the mode's single stadium, as on the PS4).
    export BB_FIFA_UI_STADIUMS=${BB_FIFA_UI_STADIUMS:-0}
    # Reverse engineering: game functions to count calls of (BB_FIFA_TRACE, ELF addresses of the
    # update's eboot), from out/fifa14-trace.txt when it exists (delete it to stop).
    [[ -z ${BB_FIFA_TRACE:-} && -f out/fifa14-trace.txt ]] && export BB_FIFA_TRACE=$(cat out/fifa14-trace.txt)
    out=out/fifa14-update
    data=out/fifa14-update-data
fi
# BB_FIFA_INSTANCE=2 (3...): a second copy of the game on the same PC (online tests). Its own linked
# image, logs and saves, and its own PSN identity (BB_USER_NAME, default Player_<n>) so the online
# server sees two players.
if [[ -n ${BB_FIFA_INSTANCE:-} && ${BB_FIFA_INSTANCE} != 1 ]]; then
    out+=-i$BB_FIFA_INSTANCE
    data+=-i$BB_FIFA_INSTANCE
    export BB_USER_NAME=${BB_USER_NAME:-Player_$BB_FIFA_INSTANCE}
    # the controller stays with the first copy; this one plays on the keyboard (focused window)
    export BB_GAMEPAD=${BB_GAMEPAD:-keyboard}
    # A local server is reached at 127.0.0.<n>: the server tells the copies apart by that address
    # (start it with --bind 127.0.0.1,127.0.0.2).
    [[ ${BB_ONLINE_SERVER:-} == 127.0.0.1 ]] && export BB_ONLINE_SERVER=127.0.0.$BB_FIFA_INSTANCE
    # PSN friend (Amistosos Online lists online friends): the first copy, whose name is the
    # runtime default "Player 1".
    [[ ${BB_PRESENCE_SERVER:-0} == 1 ]] || export BB_PEER_NAME=${BB_PEER_NAME:-Player 1}
elif [[ ${BB_FIFA_INSTANCE:-} == 1 && ${BB_PRESENCE_SERVER:-0} != 1 ]]; then
    # BB_FIFA_INSTANCE=1: the first of two copies; its PSN friend is copy 2 (Player_2).
    export BB_PEER_NAME=${BB_PEER_NAME:-Player_2}
fi
# BB_PRESENCE_SERVER=1: friends, presence and invitations through the online server, as between two
# PCs (no shared folder, no fixed friend).
# Copies on one PC share their PSN presence (the gameStatus each one sets is the friend's status
# the other one sees) through one folder.
if [[ -n ${BB_FIFA_INSTANCE:-} && ${BB_PRESENCE_SERVER:-0} != 1 ]]; then
    mkdir -p out/fifa14-presence
    # this copy's invitations from an earlier run are stale (copy 1 is Player_1, copy n Player_<n>)
    rm -f out/fifa14-presence/{invite-,online-,}Player_$BB_FIFA_INSTANCE.txt
    export BB_PRESENCE_DIR=${BB_PRESENCE_DIR:-$(cd out/fifa14-presence && pwd -W 2>/dev/null || pwd)}
fi
# With the server on this PC, copy <n> plays from 127.0.0.<n>: its game sockets (same ports in every
# copy) bind there and it announces that address to the other copy.
[[ -n ${BB_FIFA_INSTANCE:-} && ${BB_ONLINE_SERVER:-} == 127.0.0.* ]] && export BB_LOCAL_ADDRESS=${BB_LOCAL_ADDRESS:-127.0.0.$BB_FIFA_INSTANCE}
mkdir -p "$out" "$data/user"
# Locked content (BB_FIFA_UNLOCK=1, the default): the retail game still reads a loose
# /app0/user.ini into its global settings, after product.ini. A new file in the run folder, never
# in the dump. UNLOCK_ALL_UCC: every unlockable passes the game's "is it unlocked" check;
# DLC/SHOW_ALL_ITEMS: the downloadable items (boots, balls, kits) are all listed;
# POW/ENABLE_ALL_UNLOCKABLES: the EAS FC Catalogue module (powdll) reports every item as
# unlocked when it is not owned (classic kits, celebrations, boots, balls).
unlock_ini=$game/user.ini
if [[ ${BB_FIFA_UNLOCK:-1} == 1 ]]; then
    printf '%s\r\n' '// fifa14 port: all content unlocked (written by run-fifa14.sh; BB_FIFA_UNLOCK=0 removes it)' \
        'UNLOCK_ALL_UCC=1' '[DLC]' 'SHOW_ALL_ITEMS=1' '[POW]' 'ENABLE_ALL_UNLOCKABLES=1' '[]' >"$unlock_ini.new"
    # BB_FIFA_INI="KEY=1 SECTION/KEY=2" (or comma-separated): more of the game's own settings.
    # BB_FIFA_STADIUM / BB_FIFA_BALL: every match is played in that stadium / with that ball
    # (the game's STADIUM_ID / BALL_ID overrides; ids in launcher/fifa14-assets.tsv).
    extra="${BB_FIFA_INI:-}"
    [[ -n ${BB_FIFA_STADIUM:-} ]] && extra+=" STADIUM_ID=$BB_FIFA_STADIUM"
    [[ -n ${BB_FIFA_BALL:-} ]] && extra+=" BALL_ID=$BB_FIFA_BALL"
    for kv in ${extra//,/ }; do
        key=${kv%%=*}
        if [[ $key == */* ]]; then printf '[%s]\r\n%s\r\n[]\r\n' "${key%/*}" "${key##*/}=${kv#*=}"; else printf '%s\r\n' "$kv"; fi
    done >>"$unlock_ini.new"
    cmp -s "$unlock_ini.new" "$unlock_ini" 2>/dev/null && rm -f "$unlock_ini.new" || mv -f "$unlock_ini.new" "$unlock_ini"
elif [[ -f $unlock_ini ]] && grep -q 'written by run-fifa14.sh' "$unlock_ini"; then
    rm -f "$unlock_ini"
fi
# Mods (mods/<name>/...; scripts/fifa14_mods.py). BB_FIFA_MODS=0: every archive back to the original.
mkdir -p mods
python scripts/fifa14_mods.py "$game" "${BB_FIFA_MODS_DIR:-mods}" $([[ ${BB_FIFA_MODS:-1} == 1 ]] || echo --off) \
    || echo "run-fifa14: WARNING: mods not applied" >&2
log=${BB_LOG:-$out/run-$(date +%Y%m%d-%H%M%S).log}

profile=$(python scripts/game_check.py "$game") || { echo "$profile" >&2; exit 2; }
[[ $profile == fifa14 ]] || { echo "run-fifa14: profile is $profile, not fifa14" >&2; exit 2; }
export BB_GAME_PROFILE=fifa14 BB_GAME_VARIANT=$(python scripts/game_check.py "$game" --variant 2>/dev/null || echo '?')

python scripts/prepare.py "$game" --out "$out"
# link_libc.py is skipped: its boot-libc.bin is not used, and it rejects this older libc.
# The game's own DLLs are linked too and started when the game loads them (World Cup mode of the
# update = powdll, competitions = FootballCompEng, Ultimate Team = CardsDLL). BB_FIFA_DLLS=0 leaves
# them out.
lazy=()
if [[ ${BB_FIFA_DLLS:-1} == 1 ]]; then
    for dll in dlc/dlc_powdll/dlc/powdll/powdllzf.prx dlc/dlc_FootballCompEng/dlc/FootballCompEng/FootballCompEngzf.prx CardsDLLzf.prx; do
        [[ -f $game/$dll ]] && lazy+=("$dll")
    done
fi
python scripts/link_modules.py "$game" --out "$out" --modules libc.prx libSceFios2.prx ${lazy:+--lazy "${lazy[@]}"}
# BB_FIFA_RES=2560x1440 (experimental): the game itself renders at that size; BB_FIFA_MSAA=4
# changes its own multisampling (the game's default is 2).
# BB_FIFA_60=1 (default): menus, cut-scenes and replays as fast as the gameplay (the game asks for
# 30 there and paces cut-scenes at 40); their rate follows BB_VBLANK_HZ (60, 120; 240+ = no
# limit). BB_FIFA_60=0: as on the PS4.
fifa_fps=${BB_VBLANK_HZ:-60}; (( fifa_fps >= 240 )) && fifa_fps=0
if [[ -n ${BB_FIFA_RES:-} || -n ${BB_FIFA_MSAA:-} || ${BB_FIFA_60:-1} == 1 ]]; then
    patch_out=$(python scripts/fifa14_render_patch.py "$out/boot-linked.bin" --size "${BB_FIFA_RES:-1920x1080}" --msaa "${BB_FIFA_MSAA:-0}" \
        $([[ ${BB_FIFA_60:-1} == 1 ]] && echo --menus60 --fps "$fifa_fps"))
    echo "$patch_out" | grep -v '^dmem_extra_mb='
    # Above 1080p the game's video heap grows (4K: +1.5 GiB); the direct memory pool grows with it.
    extra=$(echo "$patch_out" | sed -n 's/^dmem_extra_mb=//p')
    (( ${extra:-0} > 0 )) && export BB_DMEM_MB=${BB_DMEM_MB:-$((5056 + extra))}
fi
# Online (BB_ONLINE_SERVER): the EA login uses TLS to the gosredirector, verified against EA's
# built-in CA. Replace that CA key with our private server's so the game trusts our redirector.
if [[ -n ${BB_ONLINE_SERVER:-} ]]; then
    python scripts/fifa14_online_patch.py "$out/boot-linked.bin" || echo "run-fifa14: WARNING: online CA patch failed" >&2
fi
# GRAPHICS category in the game's own settings screens (gpu/shim/fifa14_settings_ui.cpp); its
# choices go to the launcher's ini (BB_FIFA_SETTINGS_UI=0 leaves the screens as they are).
if settings_sites=$(python scripts/fifa14_settings_sites.py "$game/eboot.bin"); then
    export BB_FIFA_SETTINGS_SITES=$settings_sites
fi
# The same options in the port's menu (L3+R3) read and write the launcher's ini in any case.
export BB_FIFA_LAUNCHER_INI=${BB_FIFA_LAUNCHER_INI:-$(cygpath -m "$PWD/fifa14-launcher.ini")}
# The in-game menu's stadium / ball of the next match (gpu/shim/fifa14_match.cpp): where the match
# setup reads STADIUM_ID / BALL_ID in this executable, and the names.
if sites=$(python scripts/fifa14_match_sites.py "$game/eboot.bin"); then
    export BB_FIFA_MATCH_SITES=$sites BB_FIFA_ASSETS=$(cygpath -m "$PWD/launcher/fifa14-assets.tsv")
fi
python tools/gen_import_names.py --out "$out" --aerolib share/aerolib.inl
python scripts/content_profile.py "$game" --out "$out" --sku "${BB_CONTENT_SKU:-full}"

# Ignite engine defaults taken from the UFC 3 profile (same engine family; see run.sh):
# precise readbacks of linear images, no GPU write twins (deadlock with precise readbacks),
# Z16S8 kept as D16. All overridable.
export BB_READBACKS=${BB_READBACKS:-2} BB_READBACK_LINEAR=${BB_READBACK_LINEAR:-1}
export BB_GPU_WRITE_TWINS=${BB_GPU_WRITE_TWINS:-0} BB_Z16S8_AS_D16=${BB_Z16S8_AS_D16:-1}
export BB_NEO=${BB_NEO:-0} BB_LOG_DIR=${BB_LOG_DIR:-$PWD/$out}
# The in-game menu starts in Portuguese (pt-BR) until another language is chosen in it.
export BB_MENU_LANGUAGE=${BB_MENU_LANGUAGE:-pt}
echo "run-fifa14: log $log"
set +e
out/msys2/bin/sacredfire-game.exe "$out/boot-linked.bin" --import-names "$out/import_names.txt" \
    --content-profile "$out/content.bin" --app0 "$game" --user "$data/user" \
    --timeout "${BB_TIMEOUT:-0}" "$@" >"$log" 2>&1
code=$?
set -e
# In the log too: a silent death at startup leaves nothing else to go by (0xC00000FD = stack
# overflow, 0xC0000005 = access violation, 21 = host pthread_create failed).
printf 'run-fifa14: exit code %d (0x%X)\n' "$code" "$code" >>"$log"
echo "run-fifa14: exit code $code"
tail -40 "$log"
exit $code
