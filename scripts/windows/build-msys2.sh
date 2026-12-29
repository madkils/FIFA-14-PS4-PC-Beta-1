#!/usr/bin/env bash
# fifa14: native Windows build inside MSYS2 CLANG64 (the upstream build-windows.sh cross-builds from
# Linux with llvm-mingw). System libraries come from CLANG64 packages; magic_enum and miniz are not
# packaged there, so they are built from source into out/deps.
#   C:\msys64\usr\bin\bash.exe -lc "cd '<repo>' && bash scripts/windows/build-msys2.sh"
# Env: BB_JOBS (default 4), BB_LTO (default OFF: faster iteration), DEPS_SRC (folder that holds
# magic_enum/ and miniz/ source trees).
set -euo pipefail
cd -- "$(dirname -- "$0")/../.."
export MSYSTEM=CLANG64
export PATH="/clang64/bin:/usr/bin:$PATH"
case "$(clang -dumpmachine)" in *mingw*|*windows-gnu*) ;; *) echo "build-msys2: not a CLANG64 shell" >&2; exit 1 ;; esac
for tool in cmake ninja glslangValidator python pkgconf; do
    command -v $tool >/dev/null || { echo "build-msys2: missing $tool (pacman -S mingw-w64-clang-x86_64-$tool)" >&2; exit 1; }
done
root=$PWD/out/msys2
deps=$PWD/out/deps
src=${DEPS_SRC:-$PWD/../fifa14-windows-bbport/gpu-windows/third_party}
jobs=${BB_JOBS:-4}
mkdir -p "$root" "$deps"

build_dep() {  # name, extra cmake args...
    local name=$1; shift
    [[ -f $deps/.done-$name ]] && return
    [[ -d $src/$name ]] || { echo "build-msys2: no source for $name in $src" >&2; exit 1; }
    cmake -S "$src/$name" -B "$root/dep-$name" -G Ninja -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX="$deps" -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ "$@" >"$root/dep-$name.log" 2>&1 \
        || { tail -30 "$root/dep-$name.log" >&2; exit 1; }
    cmake --build "$root/dep-$name" --parallel "$jobs" >>"$root/dep-$name.log" 2>&1 \
        && cmake --install "$root/dep-$name" >>"$root/dep-$name.log" 2>&1 \
        || { tail -30 "$root/dep-$name.log" >&2; exit 1; }
    touch "$deps/.done-$name"
    echo "build-msys2: built $name"
}
build_dep magic_enum -DMAGIC_ENUM_OPT_BUILD_EXAMPLES=OFF -DMAGIC_ENUM_OPT_BUILD_TESTS=OFF
build_dep miniz -DBUILD_EXAMPLES=OFF -DBUILD_TESTS=OFF -DBUILD_FUZZERS=OFF -DBUILD_SHARED_LIBS=OFF
# The CLANG64 VMA package ships only include/vma/vk_mem_alloc.h, no CMake config: provide one.
[[ -f /clang64/include/vma/vk_mem_alloc.h ]] || { echo "build-msys2: pacman -S mingw-w64-clang-x86_64-vulkan-memory-allocator" >&2; exit 1; }
mkdir -p "$deps/lib/cmake/VulkanMemoryAllocator"
cat >"$deps/lib/cmake/VulkanMemoryAllocator/VulkanMemoryAllocatorConfig.cmake" <<'CFG'
if (NOT TARGET GPUOpen::VulkanMemoryAllocator)
    add_library(GPUOpen::VulkanMemoryAllocator INTERFACE IMPORTED)
    set_target_properties(GPUOpen::VulkanMemoryAllocator PROPERTIES
        INTERFACE_INCLUDE_DIRECTORIES "C:/msys64/clang64/include/vma")
endif()
CFG
# xbyak: header-only, a system package on Linux; copied into out/deps/include.
if [[ ! -f $deps/include/xbyak/xbyak.h ]]; then
    [[ -f $src/xbyak/xbyak/xbyak.h ]] || { echo "build-msys2: no xbyak source in $src" >&2; exit 1; }
    mkdir -p "$deps/include" && cp -r "$src/xbyak/xbyak" "$deps/include/"
fi
# Use the CLANG64 Vulkan loader/headers, not a Vulkan SDK installed for MSVC.
unset VULKAN_SDK VK_SDK_PATH

# FSR-Vulkan patches, as build.sh does (CRLF-normalized first: a Windows checkout may have CRLF).
python - <<'PY'
from pathlib import Path
root = Path('gpu/third_party/fsr-vulkan')
for patch in Path('gpu/patches/fsr-vulkan').glob('*.patch'):
    for line in patch.read_text().splitlines():
        if line.startswith('+++ b/'):
            t = root / line[6:].split('\t')[0]
            if t.exists() and b'\r\n' in t.read_bytes():
                t.write_bytes(t.read_bytes().replace(b'\r\n', b'\n'))
PY
for p in gpu/patches/fsr-vulkan/*.patch; do
    [[ -f $p ]] || continue
    if ! patch -d gpu/third_party/fsr-vulkan -p1 --force --reverse --dry-run <"$p" >/dev/null 2>&1; then
        patch -d gpu/third_party/fsr-vulkan -p1 --batch --forward <"$p"
    fi
done

version=$(git describe --tags --always 2>/dev/null || echo fifa14)
cmake -S gpu -B "$root/build" -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo \
    -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_PREFIX_PATH="$deps" \
    -DVulkan_INCLUDE_DIR=/clang64/include -DVulkan_LIBRARY=/clang64/lib/libvulkan-1.dll.a \
    -DVulkan_GLSLANG_VALIDATOR_EXECUTABLE=/clang64/bin/glslangValidator.exe \
    -DCMAKE_CXX_STANDARD_INCLUDE_DIRECTORIES="$deps/include" -DCMAKE_C_STANDARD_INCLUDE_DIRECTORIES="$deps/include" \
    -DBB_BUILD_VERSION="$version" -DBB_PGO=off -DBB_LTO="${BB_LTO:-OFF}" -DBB_AVPLAYER=OFF \
    -DCMAKE_SUPPRESS_REGENERATION=ON >"$root/configure.log" 2>&1 || { tail -40 "$root/configure.log" >&2; exit 1; }
echo "build-msys2: configured ($version)"
if ! ninja -C "$root/build" -j "$jobs" sacredfire-game bb-gpu-capabilities >"$root/build.log" 2>&1; then
    grep -v '^\[' "$root/build.log" | tail -60 >&2
    echo "build-msys2: build failed (full log: $root/build.log)" >&2; exit 1
fi
mkdir -p "$root/bin"
cp "$root/build/sacredfire-game.exe" "$root/build/bb-gpu-capabilities.exe" "$root/bin/"
echo "build-msys2: $root/bin/sacredfire-game.exe"
