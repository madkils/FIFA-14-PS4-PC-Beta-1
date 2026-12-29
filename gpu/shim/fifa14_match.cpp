// SPDX-License-Identifier: GPL-2.0-or-later
#include "fifa14_match.h"

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
#include <fstream>
#include <map>
#include <mutex>
#include <sstream>
#include <thread>
#include <utility>

#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#include <unistd.h>
#endif

namespace Fifa14Match {
namespace {
using u64 = std::uint64_t;
constexpr u64 ImageBase = 0x800000000ull;

/// A 5-byte call in the game's code and the bytes it had.
struct Site {
    u64 address = 0;
    unsigned char original[5]{};
    bool valid = false;
};

std::once_flag init_once;
bool available = false;
Site stadium_has, stadium_get;
std::vector<Site> ball_sites;
std::vector<Choice> stadiums, balls;
int stadium_index = 0, ball_index = 0;
std::mutex write_mutex;

bool WriteCode(u64 address, const unsigned char* bytes, std::size_t size) {
    auto* p = reinterpret_cast<unsigned char*>(address);
#ifdef _WIN32
    DWORD old = 0;
    if (!VirtualProtect(p, size, PAGE_EXECUTE_READWRITE, &old)) {
        return false;
    }
    std::memcpy(p, bytes, size);
    VirtualProtect(p, size, old, &old);
    FlushInstructionCache(GetCurrentProcess(), p, size);
#else
    const long page = sysconf(_SC_PAGESIZE);
    auto* start = reinterpret_cast<unsigned char*>(address & ~u64(page - 1));
    const std::size_t length = std::size_t(p + size - start);
    if (mprotect(start, length, PROT_READ | PROT_WRITE | PROT_EXEC) != 0) {
        return false;
    }
    std::memcpy(p, bytes, size);
    mprotect(start, length, PROT_READ | PROT_EXEC);
#endif
    return true;
}

#ifdef _WIN32
/// BB_FIFA_TRACE=0x768380,0xa22a60,... (reverse engineering, Windows): counts the calls of those
/// game functions (ELF addresses) and logs the counts that changed every 2 s. Each function's
/// prologue (simple pushes / register moves / sub rsp, at least 5 bytes) moves into a stub near
/// the image that increments a counter first; its first 5 bytes become a jmp to the stub.
struct TraceHook {
    u64 function = 0;
    volatile std::int64_t* counter = nullptr;
    std::int64_t reported = 0;
    /// "@address": the stub also records esi / edx of each call in a 256-entry ring.
    volatile std::uint32_t* ring = nullptr;
    std::map<std::pair<std::uint32_t, std::uint32_t>, std::int64_t> seen;
};
std::vector<TraceHook> trace_hooks;

/// Length of one prologue instruction that can be moved as is (no rip-relative operand, no
/// branch); 0 when it is something else.
int PrologueLength(const unsigned char* p) {
    if (p[0] == 0x55 || (p[0] >= 0x50 && p[0] <= 0x57)) return 1;                   // push r
    if (p[0] == 0x41 && p[1] >= 0x50 && p[1] <= 0x57) return 2;                     // push r8-15
    if ((p[0] & 0xf0) == 0x40 && (p[1] == 0x89 || p[1] == 0x8b) && p[2] >= 0xc0) return 3; // mov r, r
    if ((p[0] == 0x89 || p[0] == 0x8b) && p[1] >= 0xc0) return 2;                   // mov r32, r32
    if (p[0] == 0x48 && p[1] == 0x83 && p[2] == 0xec) return 4;                     // sub rsp, imm8
    if (p[0] == 0x48 && p[1] == 0x81 && p[2] == 0xec) return 7;                     // sub rsp, imm32
    // rbp-based operands (mod 10, rm 101: [rbp + disp32]), for points inside a function:
    if ((p[0] == 0x48 || p[0] == 0x4c) && p[1] == 0x8d && (p[2] & 0xc7) == 0x85) return 7; // lea
    if (p[0] == 0x83 && (p[1] & 0xc7) == 0x85) return 7; // cmp/add/... dword [rbp+d32], imm8
    if (p[0] == 0xff && p[1] == 0x90) return 6;          // call [rax + disp32] (returns to the stub)
    return 0;
}

unsigned char* NearPage() {
    // Within rel32 reach of the image: the first free 64 KiB below it.
    for (u64 at = ImageBase - 0x10000; at > ImageBase - 0x7f000000ull; at -= 0x10000) {
        void* p = VirtualAlloc(reinterpret_cast<void*>(at), 0x10000, MEM_RESERVE | MEM_COMMIT,
                               PAGE_EXECUTE_READWRITE);
        if (p) {
            return static_cast<unsigned char*>(p);
        }
    }
    return nullptr;
}

/// BB_FIFA_VTDUMP=0x379e3d0,... : once the pointer at each of those ELF addresses is set, logs
/// the virtual table of the object it points to (64 slots, as ELF addresses of the game).
void DumpVtables() {
    const char* env = std::getenv("BB_FIFA_VTDUMP");
    if (!env || !*env) {
        return;
    }
    std::vector<u64> slots;
    std::stringstream in(env);
    std::string item;
    while (std::getline(in, item, ',')) {
        // "=0x..." : the object sits at that address itself (a global object, not a pointer).
        const bool direct = !item.empty() && item[0] == '=';
        slots.push_back((ImageBase + std::strtoull(item.c_str() + (direct ? 1 : 0), nullptr, 0)) |
                        (direct ? 1ull << 63 : 0));
    }
    std::thread([slots] {
        std::vector<bool> done(slots.size());
        for (int tries = 0; tries < 600; ++tries) {
            Sleep(1000);
            for (std::size_t i = 0; i < slots.size(); ++i) {
                const u64 at = slots[i] & ~(1ull << 63);
                const u64 object = (slots[i] >> 63) ? (*reinterpret_cast<const volatile u64*>(at)
                                                           ? at : 0)
                                                    : *reinterpret_cast<const volatile u64*>(at);
                if (done[i] || !object) continue;
                const u64* vtable = *reinterpret_cast<u64* const*>(object);
                std::printf("fifa14 vtable: *%#llx = object %#llx, vtable %#llx\n",
                            (unsigned long long)(at - ImageBase), (unsigned long long)object,
                            (unsigned long long)(u64(vtable) - ImageBase));
                for (int s = 0; s < 64; ++s) {
                    std::printf("fifa14 vtable:   +%#x -> %#llx\n", s * 8,
                                (unsigned long long)(vtable[s] - ImageBase));
                }
                std::fflush(stdout);
                done[i] = true;
            }
        }
    }).detach();
}

void InstallTrace() {
    DumpVtables();
    const char* env = std::getenv("BB_FIFA_TRACE");
    if (!env || !*env) {
        return;
    }
    unsigned char* page = NearPage();
    if (!page) {
        std::printf("fifa14 trace: no memory near the image\n");
        return;
    }
    auto* counters = reinterpret_cast<std::int64_t*>(page + 0xf000); // data at the page's end
    unsigned char* rings = page + 0x8000; // 8 rings of 256 (esi, edx) pairs
    int ring_count = 0;
    unsigned char* stub = page;
    std::stringstream in(env);
    std::string item;
    while (std::getline(in, item, ',') && trace_hooks.size() < 256) {
        // "@addr": record esi / edx; "!addr": record eax (low half of rax, e.g. a vtable address
        // minus nothing: print shows it raw) and r12d.
        const bool with_rax = !item.empty() && item[0] == '!';
        const bool with_args = (!item.empty() && item[0] == '@') || with_rax;
        const u64 function =
            ImageBase + std::strtoull(item.c_str() + (with_args ? 1 : 0), nullptr, 0);
        const auto* code = reinterpret_cast<const unsigned char*>(function);
        int moved = 0;
        u64 tail_jump = 0; // a thunk: moves then `jmp rel32` (relocated into the stub)
        while (moved < 5) {
            if (code[moved] == 0xe9) {
                std::int32_t rel;
                std::memcpy(&rel, code + moved + 1, 4);
                tail_jump = function + moved + 5 + std::int64_t(rel);
                break;
            }
            const int n = PrologueLength(code + moved);
            if (!n) break;
            moved += n;
        }
        if (moved < 5 && !tail_jump) {
            std::printf("fifa14 trace: %s: prologue not movable (%02x %02x %02x %02x)\n",
                        item.c_str(), code[0], code[1], code[2], code[3]);
            continue;
        }
        TraceHook hook;
        hook.function = function;
        hook.counter = counters + trace_hooks.size();
        unsigned char* s = stub;
        if (with_args && ring_count < 8) {
            // push rax ; push rcx ; mov rax, [rip+counter] ; and eax, 255 ;
            // lea rcx, [rip+ring] ; mov [rcx+rax*8], esi ; mov [rcx+rax*8+4], edx ;
            // pop rcx ; pop rax   (the lock inc of the counter follows)
            unsigned char* ring = rings + ring_count++ * 256 * 8;
            hook.ring = reinterpret_cast<volatile std::uint32_t*>(ring);
            const auto rel = [](const void* target, const unsigned char* next) {
                return std::int32_t(static_cast<const unsigned char*>(target) - next);
            };
            s[0] = 0x50; s[1] = 0x51; s[2] = 0x52; s += 3; // push rax, rcx, rdx
            if (with_rax) {
                s[0] = 0x48; s[1] = 0x8b; s[2] = 0x54; s[3] = 0x24; s[4] = 0x10; s += 5; // rdx=rax
            }
            s[0] = 0x48; s[1] = 0x8b; s[2] = 0x05; // mov rax, [rip+disp]
            std::int32_t d = rel(const_cast<std::int64_t*>(hook.counter), s + 7);
            std::memcpy(s + 3, &d, 4); s += 7;
            s[0] = 0x25; s[1] = 0xff; s[2] = 0; s[3] = 0; s[4] = 0; s += 5; // and eax, 255
            s[0] = 0x48; s[1] = 0x8d; s[2] = 0x0d; // lea rcx, [rip+disp]
            d = rel(ring, s + 7);
            std::memcpy(s + 3, &d, 4); s += 7;
            if (with_rax) {
                s[0] = 0x89; s[1] = 0x14; s[2] = 0xc1; s += 3;   // mov [rcx+rax*8], edx (old eax)
                s[0] = 0x48; s[1] = 0xc1; s[2] = 0xea; s[3] = 0x20; s += 4; // shr rdx, 32
                s[0] = 0x89; s[1] = 0x54; s[2] = 0xc1; s[3] = 0x04; s += 4; // [..+4] = high half
            } else {
                s[0] = 0x89; s[1] = 0x34; s[2] = 0xc1; s += 3;             // mov [rcx+rax*8], esi
                s[0] = 0x89; s[1] = 0x54; s[2] = 0xc1; s[3] = 0x04; s += 4; // mov [..+4], edx
            }
            s[0] = 0x5a; s[1] = 0x59; s[2] = 0x58; s += 3; // pop rdx, rcx, rax
        }
        // lock inc qword [rip + counter] (f0 48 ff 05 disp32: 8 bytes)
        const std::int32_t to_counter = std::int32_t(reinterpret_cast<unsigned char*>(
                                                         const_cast<std::int64_t*>(hook.counter)) -
                                                     (s + 8));
        s[0] = 0xf0; s[1] = 0x48; s[2] = 0xff; s[3] = 0x05;
        std::memcpy(s + 4, &to_counter, 4);
        s += 8;
        std::memcpy(s, code, moved);
        s += moved;
        const u64 resume = tail_jump ? tail_jump : function + moved;
        const std::int32_t back = std::int32_t(resume - u64(s + 5));
        s[0] = 0xe9;
        std::memcpy(s + 1, &back, 4);
        s += 5;
        unsigned char jump[5] = {0xe9};
        const std::int32_t to_stub = std::int32_t(u64(stub) - (function + 5));
        std::memcpy(jump + 1, &to_stub, 4);
        WriteCode(function, jump, 5);
        stub = s + ((-reinterpret_cast<std::intptr_t>(s)) & 15);
        trace_hooks.push_back(hook);
    }
    std::printf("fifa14 trace: %zu functions hooked\n", trace_hooks.size());
    std::fflush(stdout);
    std::thread([] {
        for (;;) {
            Sleep(2000);
            for (auto& h : trace_hooks) {
                const std::int64_t now = *h.counter;
                if (now != h.reported) {
                    std::printf("fifa14 trace: %#llx +%lld (total %lld)\n",
                                (unsigned long long)(h.function - ImageBase),
                                (long long)(now - h.reported), (long long)now);
                    if (h.ring) {
                        // The calls since the last report (the last 256 at most).
                        const std::int64_t from = std::max(h.reported, now - 256);
                        for (std::int64_t c = from; c < now; ++c) {
                            const std::size_t at = std::size_t(c & 255) * 2;
                            const auto key = std::make_pair(h.ring[at], h.ring[at + 1]);
                            if (h.seen[key]++ == 0) {
                                std::printf("fifa14 trace:   %#llx args esi=%u edx=%u (new)\n",
                                            (unsigned long long)(h.function - ImageBase),
                                            key.first, key.second);
                            }
                        }
                    }
                    h.reported = now;
                }
            }
            std::fflush(stdout);
        }
    }).detach();
}
#else
void InstallTrace() {}
#endif

/// A site is used only when it still holds a `call rel32` (E8): the expected game version.
Site MakeSite(u64 offset) {
    Site s;
    s.address = ImageBase + offset;
    std::memcpy(s.original, reinterpret_cast<const void*>(s.address), 5);
    s.valid = s.original[0] == 0xe8;
    return s;
}

/// The STADIUM_ID block of the match setup runs once a session: `mov byte [rip + flag], 1` after
/// it, skipped while the flag is set. A thread clears the flag (data, not code) so every match
/// reads the setting again; each time it finds it set, the block has just run (logged).
volatile unsigned char* stadium_flag = nullptr;
volatile int stadium_chosen = -1;
/// The match settings' read of STADIUM_ID (the game's menus, World Cup included): 6 bytes,
/// `mov rdi, r.. ; call [rax + 0x18]`, become `mov eax, id ; nop` while a stadium is chosen.
u64 stadium_record = 0;
unsigned char stadium_record_original[6]{};
/// The stadium of a team (the World Cup links every national team to the Maracana): its first
/// 6 bytes `push rbp ; mov rbp, rsp ; push r15` become `mov eax, id ; ret` while one is chosen.
u64 team_stadium = 0;
constexpr unsigned char TeamStadiumPrologue[6] = {0x55, 0x48, 0x89, 0xe5, 0x41, 0x57};
/// The home team of a stadium, queried from the mode's database (esi stadium, edx default): a
/// stadium the World Cup database lacks gives a null result the game reads through. While one is
/// chosen, its first 3 bytes become `mov eax, edx ; ret` (the default: no home team).
u64 stadium_home = 0;
constexpr unsigned char StadiumHomePrologue[3] = {0x55, 0x48, 0x89};
/// The time of day a stadium has (esi stadium, edx wanted), from the mode's database: a stadium
/// the World Cup database lacks gets 5 (none), and the match then loads stadium 0 with lighting 5
/// (only the players are drawn). While one is chosen it returns the wanted time when it is night
/// (3), else day (1): every stadium in the list has a day version.
u64 stadium_tod = 0;
constexpr unsigned char StadiumTodPrologue[13] = {0x55, 0x48, 0x89, 0xe5, 0x41, 0x57, 0x41,
                                                  0x56, 0x41, 0x55, 0x41, 0x54, 0x53};
// mov eax, edx ; cmp eax, 3 ; je +5 ; mov eax, 1 ; ret
constexpr unsigned char StadiumTodChosen[13] = {0x89, 0xd0, 0x83, 0xf8, 0x03, 0x74, 0x05,
                                                0xb8, 0x01, 0x00, 0x00, 0x00, 0xc3};

/// The match settings screen's stadium choices (ids and names): `test al, al ; jne <the mode's own
/// list>` after asking the mode for its stadiums (the World Cup: the Maracana only).
/// BB_FIFA_UI_STADIUMS=1 (experimental) removes the jne: the list always comes from the database.
std::vector<u64> stadium_list;

void UnlockStadiumList() {
    const char* env = std::getenv("BB_FIFA_UI_STADIUMS");
    if (stadium_list.empty() || !env || env[0] != '1') {
        return;
    }
    int done = 0;
    for (const u64 site : stadium_list) {
        const auto* p = reinterpret_cast<const unsigned char*>(site);
        if (p[0] != 0x84 || p[1] != 0xc0 || p[2] != 0x0f || p[3] != 0x85) {
            std::printf("fifa14 match menu: stadium list lock at %#llx not as expected\n",
                        (unsigned long long)(site - ImageBase));
            continue;
        }
        const unsigned char nops[6] = {0x66, 0x0f, 0x1f, 0x44, 0x00, 0x00}; // 6-byte nop
        WriteCode(site + 2, nops, 6);
        ++done;
    }
    std::printf("fifa14 match menu: the settings screen's stadium list comes from the database "
                "(BB_FIFA_UI_STADIUMS, %d sites)\n", done);
}

void ApplyStadium(int id);

void WatchFlag() {
    unsigned runs = 0;
    // BB_FIFA_MATCH_NEXT=<id>@<seconds> (tests): that stadium is chosen after that many seconds.
    const char* next = std::getenv("BB_FIFA_MATCH_NEXT");
    int next_id = -1, next_after = 0;
    if (next) {
        std::sscanf(next, "%d@%d", &next_id, &next_after);
    }
    unsigned ticks = 0;
    for (;;) {
#ifdef _WIN32
        Sleep(100);
#else
        usleep(100000);
#endif
        if (next && ++ticks == unsigned(next_after) * 10) {
            ApplyStadium(next_id);
            std::printf("fifa14 match menu: (test) stadium %d from now on\n", next_id);
            std::fflush(stdout);
        }
        if (*stadium_flag) {
            *stadium_flag = 0;
            std::printf("fifa14 match menu: match setup read the stadium setting (%u): %s %d\n", ++runs,
                        stadium_chosen < 0 ? "game default" : "chosen", int(stadium_chosen));
            std::fflush(stdout);
        }
    }
}

void Init() {
    InstallTrace();
    const char* sites = std::getenv("BB_FIFA_MATCH_SITES");
    const char* assets = std::getenv("BB_FIFA_ASSETS");
    if (!sites || !*sites || !assets || !*assets) {
        return;
    }
    // stadium_has=0x..,stadium_get=0x..,stadium_flag=0x..,ball=0x..:0x..
    std::stringstream in(sites);
    std::string item;
    while (std::getline(in, item, ',')) {
        const auto eq = item.find('=');
        if (eq == std::string::npos) {
            continue;
        }
        const std::string key = item.substr(0, eq);
        std::stringstream values(item.substr(eq + 1));
        std::string value;
        while (std::getline(values, value, ':')) {
            const u64 offset = std::strtoull(value.c_str(), nullptr, 0);
            if (!offset) {
                continue;
            }
            if (key == "stadium_has") {
                stadium_has = MakeSite(offset);
            } else if (key == "stadium_get") {
                stadium_get = MakeSite(offset);
            } else if (key == "ball") {
                ball_sites.push_back(MakeSite(offset));
            } else if (key == "stadium_home") {
                stadium_home = ImageBase + offset;
            } else if (key == "stadium_tod") {
                stadium_tod = ImageBase + offset;
            } else if (key == "stadium_list") {
                stadium_list.push_back(ImageBase + offset);
            } else if (key == "team_stadium") {
                team_stadium = ImageBase + offset;
            } else if (key == "stadium_record") {
                stadium_record = ImageBase + offset;
                std::memcpy(stadium_record_original, reinterpret_cast<const void*>(stadium_record), 6);
            } else if (key == "stadium_flag") {
                stadium_flag = reinterpret_cast<volatile unsigned char*>(ImageBase + offset);
            }
        }
    }
    // `mov rdi, r.. ; call [rax + 0x18]` (the match settings' STADIUM_ID read)
    const bool record_ok = stadium_record && (stadium_record_original[0] & 0xfb) == 0x48 &&
                           stadium_record_original[1] == 0x89 && stadium_record_original[3] == 0xff &&
                           stadium_record_original[4] == 0x50 && stadium_record_original[5] == 0x18;
    const bool team_ok = team_stadium && std::memcmp(reinterpret_cast<const void*>(team_stadium),
                                                     TeamStadiumPrologue, 6) == 0;
    const bool home_ok = stadium_home && std::memcmp(reinterpret_cast<const void*>(stadium_home),
                                                     StadiumHomePrologue, 3) == 0;
    const bool tod_ok = stadium_tod && std::memcmp(reinterpret_cast<const void*>(stadium_tod),
                                                   StadiumTodPrologue, 13) == 0;
    bool sites_ok = stadium_has.valid && stadium_get.valid && stadium_flag && record_ok && team_ok &&
                    home_ok && tod_ok && !ball_sites.empty();
    for (const auto& s : ball_sites) {
        sites_ok &= s.valid;
    }
    UnlockStadiumList();
    if (sites_ok) {
        std::thread(WatchFlag).detach();
    } else {
        std::printf("fifa14 match menu: sites: has %d get %d flag %p\n", int(stadium_has.valid),
                    int(stadium_get.valid), (void*)stadium_flag);
    }
    std::ifstream file(assets);
    stadiums.push_back({-1, "Padrao do jogo"});
    balls.push_back({-1, "Padrao do jogo"});
    std::string line;
    while (std::getline(file, line)) {
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        if (line.empty() || line[0] == '#') {
            continue;
        }
        std::stringstream fields(line);
        std::string kind, id, name;
        if (!std::getline(fields, kind, '\t') || !std::getline(fields, id, '\t') ||
            !std::getline(fields, name)) {
            continue;
        }
        (kind == "stadium" ? stadiums : balls).push_back({std::atoi(id.c_str()), name});
    }
    available = sites_ok && stadiums.size() > 1 && balls.size() > 1;
    std::printf("fifa14 match menu: %s (%zu stadiums, %zu balls, %zu ball sites)\n",
                available ? "ready" : "not available (other version or no list)",
                stadiums.size() - 1, balls.size() - 1, ball_sites.size());
    std::fflush(stdout);
}

int IndexOf(const std::vector<Choice>& list, int id) {
    for (int i = 0; i < int(list.size()); ++i) {
        if (list[i].id == id) {
            return i;
        }
    }
    return 0;
}

void ApplyStadium(int id) {
    stadium_chosen = id;
    // BB_FIFA_MATCH_SKIP (tests): bit mask of the stadium patches left out while one is chosen
    // (1 time of day, 2 home team, 4 team stadium, 8 match settings record, 16 setup read).
    static const unsigned skip = [] {
        const char* env = std::getenv("BB_FIFA_MATCH_SKIP");
        return env ? unsigned(std::strtoul(env, nullptr, 0)) : 0u;
    }();
    const auto patched = [&](unsigned bit) { return id >= 0 && !(skip & bit); };
    WriteCode(stadium_tod, patched(1) ? StadiumTodChosen : StadiumTodPrologue, 13);
    if (!patched(2)) {
        WriteCode(stadium_home, StadiumHomePrologue, 3);
    } else {
        const unsigned char home[3] = {0x89, 0xd0, 0xc3}; // mov eax, edx ; ret
        WriteCode(stadium_home, home, 3);
    }
    if (!patched(4)) {
        WriteCode(team_stadium, TeamStadiumPrologue, 6);
    } else {
        unsigned char team[6] = {0xb8, 0, 0, 0, 0, 0xc3}; // mov eax, id ; ret
        std::memcpy(team + 1, &id, 4);
        WriteCode(team_stadium, team, 6);
    }
    if (!patched(8)) {
        WriteCode(stadium_record, stadium_record_original, 6);
    } else {
        unsigned char record[6] = {0xb8, 0, 0, 0, 0, 0x90}; // mov eax, id ; nop
        std::memcpy(record + 1, &id, 4);
        WriteCode(stadium_record, record, 6);
    }
    if (!patched(16)) {
        WriteCode(stadium_has.address, stadium_has.original, 5);
        WriteCode(stadium_get.address, stadium_get.original, 5);
    } else {
        const unsigned char has[5] = {0xb0, 0x01, 0x90, 0x90, 0x90}; // mov al, 1
        unsigned char get[5] = {0xb8, 0, 0, 0, 0};                   // mov eax, id
        std::memcpy(get + 1, &id, 4);
        WriteCode(stadium_get.address, get, 5);
        WriteCode(stadium_has.address, has, 5);
    }
}

void ApplyBall(int id) {
    for (const auto& s : ball_sites) {
        if (id < 0) {
            WriteCode(s.address, s.original, 5);
        } else {
            unsigned char get[5] = {0xb8, 0, 0, 0, 0}; // mov eax, id
            std::memcpy(get + 1, &id, 4);
            WriteCode(s.address, get, 5);
        }
    }
}
} // namespace

bool Available() {
    std::call_once(init_once, Init);
    return available;
}

void ApplyStartupPick() {
    // BB_FIFA_MATCH_PICK=<stadium id>:<ball id> (tests): the same as choosing them in the menu.
    // Set up at startup (not at the menu's first use): the once-a-session store is undone before
    // the first match, so the launcher's STADIUM_ID (user.ini) also holds for every match.
    const bool ready = Available();
    const char* pick = std::getenv("BB_FIFA_MATCH_PICK");
    if (!pick || !ready) {
        return;
    }
    int stadium = -1, ball = -1;
    std::sscanf(pick, "%d:%d", &stadium, &ball);
    SetStadiumIndex(IndexOf(stadiums, stadium));
    SetBallIndex(IndexOf(balls, ball));
}
const std::vector<Choice>& Stadiums() {
    Available();
    return stadiums;
}
const std::vector<Choice>& Balls() {
    Available();
    return balls;
}
int StadiumIndex() {
    return stadium_index;
}
int BallIndex() {
    return ball_index;
}
void SetStadiumIndex(int index) {
    if (!Available() || index < 0 || index >= int(stadiums.size()) || index == stadium_index) {
        return;
    }
    std::lock_guard lock(write_mutex);
    stadium_index = index;
    ApplyStadium(stadiums[index].id);
    std::printf("fifa14 match menu: stadium %d (%s)\n", stadiums[index].id, stadiums[index].name.c_str());
    std::fflush(stdout);
}
void SetBallIndex(int index) {
    if (!Available() || index < 0 || index >= int(balls.size()) || index == ball_index) {
        return;
    }
    std::lock_guard lock(write_mutex);
    ball_index = index;
    ApplyBall(balls[index].id);
    std::printf("fifa14 match menu: ball %d (%s)\n", balls[index].id, balls[index].name.c_str());
    std::fflush(stdout);
}
} // namespace Fifa14Match
