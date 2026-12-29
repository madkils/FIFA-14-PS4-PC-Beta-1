#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Baixa as dependências, compila o port e monta o pacote em out/beta (chamado pelo compilar.cmd).
# Env: BB_JOBS (padrão 4), NOME (padrão MinhaBeta).
set -euo pipefail
cd -- "$(dirname -- "$0")/../.."
export MSYSTEM=CLANG64 PATH="/clang64/bin:/usr/bin:$PATH"
echo "== 1/5 pacotes do MSYS2"
p=mingw-w64-clang-x86_64
pacman -S --needed --noconfirm git patch unzip openssl $p-{clang,lld,llvm,cmake,ninja,pkgconf,python,glslang,boost,fmt,robin-map,sdl3,spirv-headers,spirv-tools,vulkan-headers,vulkan-loader,vulkan-memory-allocator,xxhash,zydis} >/dev/null
echo "== 2/5 bibliotecas (versões fixas)"
pega() {  # pasta, repositório, commit
    [[ -f $1/.commit && $(<"$1/.commit") == "$3" ]] && return
    rm -rf "$1"; mkdir -p "$1"
    git -c init.defaultBranch=main init -q "$1"
    git -C "$1" -c core.autocrlf=false fetch -q --depth 1 "$2" "$3"
    git -C "$1" -c core.autocrlf=false checkout -q FETCH_HEAD
    rm -rf "$1/.git"; echo "$3" >"$1/.commit"; echo "   ${1##*/}"
}
d=out/deps-src
pega $d/magic_enum https://github.com/Neargye/magic_enum.git e046b69a3736d314fad813e159b1c192eaef92cd
pega $d/miniz https://github.com/richgel999/miniz.git 77d0dce8627735138c51770d1799a1ef48f2117d
pega $d/xbyak https://github.com/herumi/xbyak.git 9d8ff37306f39c6a71cf998078cbe880ce5dc224
pega gpu/third_party/fsr-vulkan https://github.com/FireBurn/FSR-Vulkan.git c64f093404125e960813f95f1996c14780f0dd69
pega gpu/third_party/imgui https://github.com/ocornut/imgui.git f1cc2ae15e53a861a874c3034aae6798fde194ab
pega third_party/LibAtrac9 https://github.com/Thealexbarney/LibAtrac9.git efca2e3af35562a09a9bb6deed90e45b4b824dc4
echo "== 3/5 chaves de PKG (do shadPS4) e certificados do online"
[[ -f launcher/fifa14/PkgKeys.cs ]] || python tools/fifa14_pkgkeys.py
[[ -f tools/fifa14-online/leaf_key.pem ]] || (cd tools/fifa14-online && MSYS2_ARG_CONV_EXCL='*' bash make-certs.sh >/dev/null 2>&1)
echo "== 4/5 compilando o jogo (demora)"
DEPS_SRC=$PWD/$d bash scripts/windows/build-msys2.sh
echo "== 5/5 pacote"
bash scripts/package-fifa14-beta.sh "${NOME:-MinhaBeta}"
