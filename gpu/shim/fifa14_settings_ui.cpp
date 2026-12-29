// SPDX-License-Identifier: GPL-2.0-or-later
#include "fifa14_settings_ui.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <mutex>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <SDL3/SDL.h>

#include "fifa14_match.h"

#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#include <unistd.h>
#endif

#define SYSV __attribute__((sysv_abi))

namespace Fifa14SettingsUi {
namespace {
using u64 = std::uint64_t;
constexpr u64 ImageBase = 0x800000000ull;
/// GetCategoryNames fills ids 0..19 (MATCH 0, RULES 1, AUDIO 2, VISUAL 3, CAMERA 7, ...).
constexpr int Category = 20;
/// The game's settings go up to about 100 (their table is indexed by id); these are only ever
/// seen by the hooked methods.
constexpr int FirstSetting = 200;
constexpr const char* CategoryName = "GRÁFICOS";

struct Option {
    const char* title;
    const char* description;
    const char* key; ///< in fifa14-launcher.ini; null: an action (quit)
    std::vector<std::pair<const char*, const char*>> choices; ///< ini value, label
};

const std::vector<Option>& Options() {
    static const std::vector<Option> options = {
        {"Resolução", "Tamanho em que o jogo desenha a imagem. Vale ao reiniciar o jogo.", "render",
         {{"1280x720", "1280 x 720 (PC fraco)"}, {"1600x900", "1600 x 900"}, {"1920x1080", "1920 x 1080"}, {"2560x1440", "2560 x 1440"}, {"3840x2160", "3840 x 2160 (4K)"}}},
        {"Antisserrilhamento", "Suavização das bordas (MSAA do próprio jogo). Vale ao reiniciar o jogo.",
         "aa", {{"2", "MSAA 2x (igual ao PS4)"}, {"4", "MSAA 4x"}}},
        {"Modo de tela", "Tela cheia ou janela. Muda na hora.", "tela",
         {{"cheia", "Tela cheia"}, {"janela", "Janela"}}},
        {"Limite de FPS", "Quadros por segundo. Vale ao reiniciar o jogo.", "fps",
         {{"ps4", "Padrão PS4"}, {"60", "60 FPS em tudo"}, {"120", "120 FPS"}, {"livre", "Sem limite"}}},
        {"Sair do jogo", "Escolha \"Sair agora\" para fechar o jogo.", nullptr,
         {{"", "Não"}, {"", "Sair agora"}}},
    };
    return options;
}

std::array<std::atomic<int>, 8> current{};
std::atomic<int> fullscreen_request{-1};
std::mutex ini_mutex;
std::string ini_path;
bool log_calls = false;

/// The method offsets in the service's virtual table (BB_FIFA_SETTINGS_SITES).
struct Sites {
    u64 service = 0, value_service = 0;
    int categories = -1, names = -1, settings = -1, description = -1, ids = -1, strings = -1,
        image = -1, get = -1, set = -1, def = -1;
} sites;

/// The game's methods that the hooks replaced (absolute addresses).
u64 orig_categories, orig_names, orig_settings, orig_description, orig_ids, orig_strings, orig_image,
    orig_get, orig_set, orig_def;

template <typename R, typename... A>
R CallMethod(void* object, int offset, A... args) {
    using Fn = R(SYSV*)(void*, A...);
    void** table = *reinterpret_cast<void***>(object);
    return reinterpret_cast<Fn>(table[offset / 8])(object, args...);
}

template <typename R, typename... A>
R CallOriginal(u64 fn, A... args) {
    using Fn = R(SYSV*)(A...);
    return reinterpret_cast<Fn>(fn)(args...);
}

bool Mine(int setting) {
    return setting >= FirstSetting && setting < FirstSetting + int(Options().size());
}

// --- fifa14-launcher.ini ---------------------------------------------------------------------

std::string IniGet(const char* key) {
    std::ifstream in(ini_path);
    std::string line;
    const std::string prefix = std::string(key) + "=";
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.rfind(prefix, 0) == 0) return line.substr(prefix.size());
    }
    return {};
}

void IniSet(const char* key, const char* value) {
    if (ini_path.empty()) return;
    std::scoped_lock lock{ini_mutex};
    std::vector<std::string> lines;
    {
        std::ifstream in(ini_path);
        std::string line;
        while (std::getline(in, line)) {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            lines.push_back(line);
        }
    }
    const std::string prefix = std::string(key) + "=";
    bool done = false;
    for (auto& line : lines) {
        if (line.rfind(prefix, 0) == 0) {
            line = prefix + value;
            done = true;
        }
    }
    if (!done) lines.push_back(prefix + value);
    std::ofstream out(ini_path, std::ios::binary | std::ios::trunc);
    for (const auto& line : lines) out << line << "\r\n";
    std::printf("fifa14 settings ui: %s=%s saved to %s\n", key, value, ini_path.c_str());
    std::fflush(stdout);
}

void LoadCurrent() {
    const auto& options = Options();
    for (std::size_t i = 0; i < options.size(); ++i) {
        current[i] = 0;
        if (!options[i].key) continue;
        std::string value = IniGet(options[i].key);
        if (!std::strcmp(options[i].key, "tela")) {
            // the window as it is now (the launcher sets BB_FULLSCREEN from the same choice)
            if (const char* fs = std::getenv("BB_FULLSCREEN"); fs && *fs) {
                value = fs[0] == '1' ? "cheia" : "janela";
            }
        }
        for (std::size_t c = 0; c < options[i].choices.size(); ++c) {
            if (value == options[i].choices[c].first) current[i] = int(c);
        }
    }
}

void Apply(int index, int choice) {
    const Option& o = Options()[index];
    if (choice < 0 || choice >= int(o.choices.size())) return;
    std::printf("fifa14 settings ui: %s -> %s\n", o.title, o.choices[choice].second);
    std::fflush(stdout);
    if (!o.key) { // quit
        if (choice == 1) {
            SDL_Event quit{};
            quit.type = SDL_EVENT_QUIT;
            SDL_PushEvent(&quit);
        }
        return;
    }
    const int before = current[index].exchange(choice);
    if (before == choice) return;
    IniSet(o.key, o.choices[choice].first);
    if (!std::strcmp(o.key, "tela")) fullscreen_request = choice == 0 ? 1 : 0;
}

// --- Lists the game's methods fill, to read what they put in -------------------------------

/// The game's int and string lists have SetSize at +0x10 and Set(index, value) at +0x18; the
/// methods forwarded through these use nothing else.
struct IntProxy {
    void** table;
    std::vector<int> values;
};
struct StrProxy {
    void** table;
    std::vector<std::string> values;
};
SYSV u64 ProxyNothing(void*) { return 0; }
SYSV void IntSize(IntProxy* p, int n) { p->values.assign(n > 0 ? n : 0, 0); }
SYSV void IntSet(IntProxy* p, int i, int v) {
    if (i >= 0 && i < int(p->values.size())) p->values[i] = v;
}
SYSV void StrSize(StrProxy* p, int n) { p->values.assign(n > 0 ? n : 0, {}); }
SYSV void StrSet(StrProxy* p, int i, const char* s) {
    if (i >= 0 && i < int(p->values.size()) && s) p->values[i] = s;
}
void* int_table[32];
void* str_table[32];

/// The picture fields (assetType, assetID) the game's method writes, read back.
struct FieldProxy {
    void** table;
    std::vector<std::pair<std::string, std::string>> fields;
};
SYSV void FieldSet(FieldProxy* p, const char* key, const char* value) {
    if (key && value) p->fields.emplace_back(key, value);
}
void* field_table[32];

void SetupProxies() {
    for (int i = 0; i < 32; ++i) {
        int_table[i] = str_table[i] = reinterpret_cast<void*>(&ProxyNothing);
    }
    int_table[2] = reinterpret_cast<void*>(&IntSize);
    int_table[3] = reinterpret_cast<void*>(&IntSet);
    str_table[2] = reinterpret_cast<void*>(&StrSize);
    str_table[3] = reinterpret_cast<void*>(&StrSet);
    for (int i = 0; i < 32; ++i) {
        field_table[i] = reinterpret_cast<void*>(&ProxyNothing);
    }
    field_table[5] = reinterpret_cast<void*>(&FieldSet);
}

/// Strings handed back to the game stay alive (a list may keep the pointer).
const char* Intern(const std::string& s) {
    static std::mutex m;
    static std::set<std::string> pool;
    std::scoped_lock lock{m};
    return pool.insert(s).first->c_str();
}

void LogFirst(const char* what, int a, int b) {
    static std::mutex m;
    static std::set<std::string> seen;
    char buffer[96];
    std::snprintf(buffer, sizeof(buffer), "%s(%d, %d)", what, a, b);
    std::scoped_lock lock{m};
    if (log_calls || seen.insert(buffer).second) {
        std::printf("fifa14 settings ui: %s\n", buffer);
        std::fflush(stdout);
    }
}

// --- Stadium and ball in screens that lock them (the World Cup) ------------------------------

/// The game's stadium and ball settings (BB_FIFA_UI_MATCH_SETTINGS=<stadium>:<ball> overrides).
/// Where the game offers one choice only (the World Cup: Maracana, Brazuca), the port's lists
/// (launcher/fifa14-assets.tsv, the same as its menu) take their place, and a choice goes through
/// Fifa14Match, which already makes every match use it.
int stadium_setting = 6, ball_setting = 3; // StadiumNameInfo, Ball (the game's setting names)
enum MatchKind { NotMatch = -1, StadiumKind = 0, BallKind = 1 };
std::atomic<bool> unlocked[2]{};

MatchKind KindOf(int setting) {
    if (setting == stadium_setting) return StadiumKind;
    if (setting == ball_setting) return BallKind;
    return NotMatch;
}

bool Unlocked(int setting) {
    const MatchKind k = KindOf(setting);
    return k != NotMatch && unlocked[k];
}

const std::vector<Fifa14Match::Choice>& MatchList(MatchKind k) {
    return k == StadiumKind ? Fifa14Match::Stadiums() : Fifa14Match::Balls();
}

// --- The hooks -------------------------------------------------------------------------------

SYSV void HookCategories(void* service, int mode, void* list) {
    IntProxy p{int_table, {}};
    CallOriginal<void>(orig_categories, service, mode, &p);
    bool add = false;
    for (const int c : p.values) add |= c == 2 || c == 3; // the screens with AUDIO or VISUAL
    for (const int c : p.values) add &= c != Category;
    {
        std::string ids;
        for (const int c : p.values) ids += " " + std::to_string(c);
        static std::mutex m;
        static std::set<std::string> seen;
        std::scoped_lock lock{m};
        if (log_calls || seen.insert(std::to_string(mode) + ":" + ids).second) {
            std::printf("fifa14 settings ui: categories of mode %d:%s%s\n", mode, ids.c_str(),
                        add ? " (+ graphics)" : "");
            std::fflush(stdout);
        }
    }
    const int n = int(p.values.size());
    CallMethod<void>(list, 0x10, n + (add ? 1 : 0));
    for (int i = 0; i < n; ++i) CallMethod<void>(list, 0x18, i, p.values[i]);
    if (add) CallMethod<void>(list, 0x18, n, Category);
}

SYSV void HookNames(void* service, int mode, void* list) {
    StrProxy p{str_table, {}};
    CallOriginal<void>(orig_names, service, mode, &p);
    LogFirst("GetCategoryNames", mode, int(p.values.size()));
    const int n = std::max(int(p.values.size()), Category + 1);
    CallMethod<void>(list, 0x10, n);
    for (int i = 0; i < n; ++i) {
        const char* s = i == Category ? CategoryName
                        : i < int(p.values.size()) ? Intern(p.values[i]) : "";
        CallMethod<void>(list, 0x18, i, s);
    }
}

SYSV void HookSettings(void* service, int mode, int category, void* list) {
    if (category != Category) {
        CallOriginal<void>(orig_settings, service, mode, category, list);
        return;
    }
    LogFirst("GetCategorySettingsIDs", mode, category);
    const int n = int(Options().size());
    CallMethod<void>(list, 0x10, n);
    for (int i = 0; i < n; ++i) CallMethod<void>(list, 0x18, i, FirstSetting + i);
}

SYSV void HookDescription(void* service, int mode, int setting, void* out) {
    if (!Mine(setting)) {
        CallOriginal<void>(orig_description, service, mode, setting, out);
        return;
    }
    LogFirst("GetSettingDescription", mode, setting);
    const Option& o = Options()[setting - FirstSetting];
    CallMethod<void>(out, 0x28, "description", o.description);
    CallMethod<void>(out, 0x28, "title", o.title);
    // "toggle" is the ◀ choice ▶ row of the game's own choice settings; without it the screen
    // draws a slider (the game's settings of type 0).
    CallMethod<void>(out, 0x28, "controlType", "toggle");
}

SYSV void HookIds(void* service, int mode, int setting, void* list) {
    if (Unlocked(setting)) {
        const int n = int(MatchList(KindOf(setting)).size());
        CallMethod<void>(list, 0x10, n);
        for (int i = 0; i < n; ++i) CallMethod<void>(list, 0x18, i, i);
        return;
    }
    if (!Mine(setting)) {
        CallOriginal<void>(orig_ids, service, mode, setting, list);
        return;
    }
    LogFirst("GetChoiceListIDs", mode, setting);
    const Option& o = Options()[setting - FirstSetting];
    CallMethod<void>(list, 0x10, int(o.choices.size()));
    for (int i = 0; i < int(o.choices.size()); ++i) CallMethod<void>(list, 0x18, i, i);
}

SYSV void HookStrings(void* service, int mode, int setting, void* list) {
    const MatchKind kind = KindOf(setting);
    if (!Mine(setting) && (kind != NotMatch || log_calls)) {
        // the game's list first: one choice only = locked by the mode
        StrProxy p{str_table, {}};
        CallOriginal<void>(orig_strings, service, mode, setting, &p);
        if (log_calls) {
            std::string first;
            for (std::size_t i = 0; i < p.values.size() && i < 4; ++i) first += " [" + p.values[i] + "]";
            std::printf("fifa14 settings ui: choices of setting %d (mode %d): %zu%s\n", setting, mode,
                        p.values.size(), first.c_str());
            std::fflush(stdout);
        }
        if (kind != NotMatch && Fifa14Match::Available() && p.values.size() <= 1) {
            if (!unlocked[kind].exchange(true)) {
                std::printf("fifa14 settings ui: %s list unlocked (the game offered %s)\n",
                            kind == StadiumKind ? "stadium" : "ball",
                            p.values.empty() ? "nothing" : p.values[0].c_str());
                std::fflush(stdout);
            }
            const auto& choices = MatchList(kind);
            CallMethod<void>(list, 0x10, int(choices.size()));
            for (int i = 0; i < int(choices.size()); ++i) {
                const char* name = i == 0 ? (p.values.empty() ? "Padrão do jogo"
                                                              : p.values[0].rfind("Padr", 0) == 0
                                                                ? "Padrão do jogo"
                                                                : Intern("Padrão (" + p.values[0] + ")"))
                                          : choices[i].name.c_str();
                CallMethod<void>(list, 0x18, i, name);
            }
            return;
        }
        if (kind != NotMatch) unlocked[kind] = false;
        CallMethod<void>(list, 0x10, int(p.values.size()));
        for (int i = 0; i < int(p.values.size()); ++i) {
            CallMethod<void>(list, 0x18, i, Intern(p.values[i]));
        }
        return;
    }
    if (!Mine(setting)) {
        CallOriginal<void>(orig_strings, service, mode, setting, list);
        return;
    }
    LogFirst("GetChoiceListDisplayStrings", mode, setting);
    const Option& o = Options()[setting - FirstSetting];
    CallMethod<void>(list, 0x10, int(o.choices.size()));
    for (int i = 0; i < int(o.choices.size()); ++i) {
        CallMethod<void>(list, 0x18, i, o.choices[i].second);
    }
}

SYSV void HookImage(void* service, int a0, int a1, int setting, int a3, void* out) {
    // a3: the choice the screen shows. The game's ball picture follows it (ball_<id>); its stadium
    // picture ("stadium", "<id>_<time of day>") follows the game's own setting instead, the
    // Maracana in the World Cup: the chosen stadium's id goes in its place.
    if (Unlocked(setting) && a3 > 0 && a3 < int(MatchList(KindOf(setting)).size())) {
        const int id = MatchList(KindOf(setting))[a3].id;
        if (KindOf(setting) == BallKind) {
            CallOriginal<void>(orig_image, service, a0, a1, setting, id, out);
            return;
        }
        FieldProxy p{field_table, {}};
        CallOriginal<void>(orig_image, service, a0, a1, setting, a3, &p);
        for (auto& [key, value] : p.fields) {
            if (key == "assetID") {
                const auto cut = value.find('_');
                value = std::to_string(id) + (cut == std::string::npos ? "_0" : value.substr(cut));
            }
        }
        for (const auto& [key, value] : p.fields) {
            CallMethod<void>(out, 0x28, Intern(key), Intern(value));
        }
        return;
    }
    if (!Mine(setting)) {
        CallOriginal<void>(orig_image, service, a0, a1, setting, a3, out);
        return;
    }
    CallMethod<void>(out, 0x28, "assetType", "settingsImg");
    CallMethod<void>(out, 0x28, "assetID", "01");
}

/// The value holder: SetInt at +0x20 (Get/GetDefault), GetInt at +0x20 (Set).
SYSV void HookGet(void* service, int mode, int setting, void* ret) {
    if (Unlocked(setting)) {
        CallMethod<void>(ret, 0x20, KindOf(setting) == StadiumKind ? Fifa14Match::StadiumIndex()
                                                                   : Fifa14Match::BallIndex());
        return;
    }
    if (!Mine(setting)) {
        CallOriginal<void>(orig_get, service, mode, setting, ret);
        return;
    }
    LogFirst("GetCurrentSettingValue", mode, setting);
    CallMethod<void>(ret, 0x20, int(current[setting - FirstSetting]));
}

SYSV void HookDefault(void* service, int mode, int setting, void* ret) {
    if (Unlocked(setting)) {
        CallMethod<void>(ret, 0x20, 0);
        return;
    }
    if (!Mine(setting)) {
        CallOriginal<void>(orig_def, service, mode, setting, ret);
        return;
    }
    CallMethod<void>(ret, 0x20, 0);
}

SYSV void HookSet(void* service, int mode, int setting, void* value) {
    if (Unlocked(setting)) {
        const int choice = CallMethod<int>(value, 0x20);
        std::printf("fifa14 settings ui: %s choice %d from the game's screen\n",
                    KindOf(setting) == StadiumKind ? "stadium" : "ball", choice);
        std::fflush(stdout);
        if (KindOf(setting) == StadiumKind) Fifa14Match::SetStadiumIndex(choice);
        else Fifa14Match::SetBallIndex(choice);
        return;
    }
    if (log_calls && !Mine(setting)) {
        std::printf("fifa14 settings ui: game setting %d set (mode %d)\n", setting, mode);
        std::fflush(stdout);
    }
    if (!Mine(setting)) {
        CallOriginal<void>(orig_set, service, mode, setting, value);
        return;
    }
    const int choice = CallMethod<int>(value, 0x20);
    LogFirst("SetCurrentSettingValue", setting, choice);
    Apply(setting - FirstSetting, choice);
}

// --- Installing ------------------------------------------------------------------------------

bool InImage(u64 p) {
    return p > ImageBase && p < ImageBase + 0x10000000ull;
}

/// Replaces table[offset] with fn; returns the old entry (0 when it does not look like code).
u64 Replace(u64* table, int offset, void* fn) {
    u64* slot = table + offset / 8;
    const u64 old = *slot;
    if (!InImage(old)) return 0;
#ifdef _WIN32
    DWORD before = 0;
    if (!VirtualProtect(slot, 8, PAGE_READWRITE, &before)) return 0;
    *slot = reinterpret_cast<u64>(fn);
    DWORD ignored = 0;
    VirtualProtect(slot, 8, before, &ignored);
#else
    const long page = sysconf(_SC_PAGESIZE);
    void* start = reinterpret_cast<void*>(reinterpret_cast<u64>(slot) & ~u64(page - 1));
    mprotect(start, page * 2, PROT_READ | PROT_WRITE);
    *slot = reinterpret_cast<u64>(fn);
#endif
    return old;
}

void Install() {
    const auto service_ptr = reinterpret_cast<volatile u64*>(ImageBase + sites.service);
    const auto value_ptr = reinterpret_cast<volatile u64*>(ImageBase + sites.value_service);
    for (int tries = 0; tries < 1200 && (!*service_ptr || !*value_ptr); ++tries) {
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    if (!*service_ptr || !*value_ptr) {
        std::printf("fifa14 settings ui: the settings service was not created\n");
        std::fflush(stdout);
        return;
    }
    u64* table = *reinterpret_cast<u64**>(*service_ptr);
    u64* value_table = *reinterpret_cast<u64**>(*value_ptr);
    orig_categories = Replace(table, sites.categories, reinterpret_cast<void*>(&HookCategories));
    orig_names = Replace(table, sites.names, reinterpret_cast<void*>(&HookNames));
    orig_settings = Replace(table, sites.settings, reinterpret_cast<void*>(&HookSettings));
    orig_description = Replace(table, sites.description, reinterpret_cast<void*>(&HookDescription));
    orig_ids = Replace(table, sites.ids, reinterpret_cast<void*>(&HookIds));
    orig_strings = Replace(table, sites.strings, reinterpret_cast<void*>(&HookStrings));
    orig_image = Replace(table, sites.image, reinterpret_cast<void*>(&HookImage));
    orig_get = Replace(value_table, sites.get, reinterpret_cast<void*>(&HookGet));
    orig_set = Replace(value_table, sites.set, reinterpret_cast<void*>(&HookSet));
    orig_def = Replace(value_table, sites.def, reinterpret_cast<void*>(&HookDefault));
    const bool ok = orig_categories && orig_names && orig_settings && orig_description && orig_ids &&
                    orig_strings && orig_image && orig_get && orig_set && orig_def;
    std::printf("fifa14 settings ui: %s (service %#llx, table %#llx%s)\n",
                ok ? "graphics category added to the game's settings" : "NOT all methods hooked",
                (unsigned long long)*service_ptr, (unsigned long long)(u64(table) - ImageBase),
                *service_ptr == *value_ptr ? "" : ", separate value service");
    std::fflush(stdout);
}
} // namespace

void Init() {
    static std::once_flag once;
    std::call_once(once, [] {
        // The port's own menu shows the same options (from the ini) even without the hooks.
        if (const char* path = std::getenv("BB_FIFA_LAUNCHER_INI")) ini_path = path;
        if (const char* l = std::getenv("BB_FIFA_SETTINGS_LOG")) log_calls = l[0] == '1';
        LoadCurrent();
        if (const char* m = std::getenv("BB_FIFA_UI_MATCH_SETTINGS")) {
            std::sscanf(m, "%d:%d", &stadium_setting, &ball_setting);
        }
        const char* env = std::getenv("BB_FIFA_SETTINGS_SITES");
        if (!env || !*env) return;
        if (const char* off = std::getenv("BB_FIFA_SETTINGS_UI"); off && off[0] == '0') return;
        std::stringstream in(env);
        std::string item;
        while (std::getline(in, item, ',')) {
            const auto eq = item.find('=');
            if (eq == std::string::npos) continue;
            const std::string key = item.substr(0, eq);
            const u64 v = std::strtoull(item.c_str() + eq + 1, nullptr, 0);
            if (key == "service") sites.service = v;
            else if (key == "value_service") sites.value_service = v;
            else if (key == "categories") sites.categories = int(v);
            else if (key == "names") sites.names = int(v);
            else if (key == "settings") sites.settings = int(v);
            else if (key == "description") sites.description = int(v);
            else if (key == "ids") sites.ids = int(v);
            else if (key == "strings") sites.strings = int(v);
            else if (key == "image") sites.image = int(v);
            else if (key == "get") sites.get = int(v);
            else if (key == "set") sites.set = int(v);
            else if (key == "default") sites.def = int(v);
        }
        if (!sites.service || !sites.value_service || sites.categories < 0 || sites.names < 0 ||
            sites.settings < 0 || sites.description < 0 || sites.ids < 0 || sites.strings < 0 ||
            sites.image < 0 || sites.get < 0 || sites.set < 0 || sites.def < 0) {
            std::printf("fifa14 settings ui: incomplete BB_FIFA_SETTINGS_SITES\n");
            return;
        }
        SetupProxies();
        std::thread(Install).detach();
    });
}

bool Available() {
    return !ini_path.empty();
}

int OptionCount() {
    return int(Options().size());
}

const char* OptionTitle(int option) {
    return Options()[option].title;
}

const char* OptionDescription(int option) {
    return Options()[option].description;
}

bool OptionIsAction(int option) {
    return Options()[option].key == nullptr;
}

int ChoiceCount(int option) {
    return int(Options()[option].choices.size());
}

const char* ChoiceLabel(int option, int choice) {
    return Options()[option].choices[choice].second;
}

int Current(int option) {
    return current[option];
}

void Choose(int option, int choice) {
    Apply(option, choice);
}

int TakeFullscreenRequest() {
    return fullscreen_request.exchange(-1);
}
} // namespace Fifa14SettingsUi
