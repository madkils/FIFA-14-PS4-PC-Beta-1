/* fifa14: offline implementations of the FIFA 14 (CUSA00111, SDK 1.x) imports no other runtime
 * file provides. Everything here is the "no network, nobody signed in to social services"
 * contract: dialogs finish at once with an empty result, party and companion apps report no
 * events, POSIX sockets fail with ENETDOWN. Each first call is logged once, so the log shows
 * which of these the game really reaches. */
#include "runtime.h"
#include <stdio.h>
#include <string.h>

#define ENETDOWN_GUEST 50                /* FreeBSD errno, as the PS4 libc uses */
#define DIALOG_NOT_INITIALIZED ((int32_t)0x80B80003)
#define DIALOG_STATUS_FINISHED 3
#define COMPANION_NO_EVENT ((int32_t)0x80AD0008)

static void once(const char *name, int *seen) {
    if (!__atomic_exchange_n(seen, 1, __ATOMIC_RELAXED)) printf("Runtime: fifa14 offline stub %s\n", name);
}
#define NOTE(name) do { static int seen_; once(name, &seen_); } while (0)

/* Dialogs with no UI here: Initialize/Open succeed, the status is FINISHED, the result empty. */
typedef struct { int initialized; } Dialog;
static Dialog facebook, friends, error_dialog;
static int32_t d_init(Dialog *d) { d->initialized = 1; return 0; }
static int32_t d_term(Dialog *d) { if (!d->initialized) return DIALOG_NOT_INITIALIZED; d->initialized = 0; return 0; }
static int32_t d_status(Dialog *d) { return d->initialized ? DIALOG_STATUS_FINISHED : 0; }
static int32_t d_open(Dialog *d) { return d->initialized ? 0 : DIALOG_NOT_INITIALIZED; }

static ABI int32_t fb_init(void) { NOTE("sceNpSnsFacebookDialogInitialize"); return d_init(&facebook); }
static ABI int32_t fb_term(void) { return d_term(&facebook); }
static ABI int32_t fb_open(const void *p) { (void)p; return d_open(&facebook); }
static ABI int32_t fb_status(void) { return d_status(&facebook); }
static ABI int32_t fb_close(void) { return 0; }
static ABI int32_t fb_result(void *r) { if (r) memset(r, 0, 8); return 0; }

static ABI int32_t fl_init(void) { NOTE("sceNpFriendListDialogInitialize"); return d_init(&friends); }
static ABI int32_t fl_term(void) { return d_term(&friends); }
static ABI int32_t fl_open(const void *p) { (void)p; return d_open(&friends); }
static ABI int32_t fl_status(void) { return d_status(&friends); }
static ABI int32_t fl_result(void *r) { if (r) memset(r, 0, 8); return 0; }

static ABI int32_t ed_init(void) { NOTE("sceErrorDialogInitialize"); return d_init(&error_dialog); }
static ABI int32_t ed_term(void) { return d_term(&error_dialog); }
static ABI int32_t ed_open(const int32_t *p) {
    /* SceErrorDialogParam: size, errorCode, userId. The code says why the game stopped. */
    if (p) printf("Runtime: fifa14 error dialog, code %#x\n", (unsigned)p[1]);
    return d_open(&error_dialog);
}
static ABI int32_t ed_status(void) { return d_status(&error_dialog); }

/* NpParty: no party; the handler is never called. */
static ABI int32_t party_init(const void *p) { (void)p; NOTE("sceNpPartyInitialize"); return 0; }
static ABI int32_t party_ok(void) { return 0; }
static ABI int32_t party_register(const void *h, void *arg) { (void)h; (void)arg; return 0; }

/* Screenshots of the game screen: nothing to configure. */
static ABI int32_t screenshot_param(const void *p) { (void)p; return 0; }

/* Companion apps (PS4 second screen): no connection, so no events. */
static ABI int32_t companion_event(void *e) { (void)e; return COMPANION_NO_EVENT; }

/* POSIX sockets: offline. */
static int32_t net_down(const char *name) {
    printf("Runtime: fifa14 offline socket call %s -> ENETDOWN\n", name);
    *runtime_errno() = ENETDOWN_GUEST;
    return -1;
}
static ABI int32_t s_accept(int s, void *a, void *l) { (void)s; (void)a; (void)l; return net_down("accept"); }
static ABI int32_t s_bind(int s, const void *a, uint32_t l) { (void)s; (void)a; (void)l; return net_down("bind"); }
static ABI int32_t s_connect(int s, const void *a, uint32_t l) { (void)s; (void)a; (void)l; return net_down("connect"); }
static ABI int32_t s_listen(int s, int n) { (void)s; (void)n; return net_down("listen"); }
static ABI int32_t s_name(int s, void *a, void *l) { (void)s; (void)a; (void)l; return net_down("getsockname/getpeername"); }
static ABI int64_t s_recv(int s, void *b, uint64_t n, int f) { (void)s; (void)b; (void)n; (void)f; return net_down("recv"); }
static ABI int64_t s_send(int s, const void *b, uint64_t n, int f) { (void)s; (void)b; (void)n; (void)f; return net_down("send"); }

/* EAWebKit.prx (store / web pages) is not linked; its one eboot import returns 0. */
static ABI int64_t eawebkit_stub(void) { NOTE("EAWebKit qiOZEn26Kds"); return 0; }

static const struct { const char *nid; void *fn; } table[] = {
    {"tdQArULbNQk", fb_init}, {"cdqOFyupRS4", fb_term}, {"Hi3onqHSN6M", fb_open},
    {"fjV7C8H0Y8k", fb_status}, {"YSUOhyK9Jd4", fb_close}, {"AifdcI1aKas", fb_result},
    {"2L-W-ZYn2Qo", fl_init}, {"ECEzk+K9L2k", fl_term}, {"zUM-RG5Hmyc", fl_open},
    {"frwz3eyuA6w", fl_status}, {"Z4JJhXCnIvY", fl_result},
    {"I88KChlynSs", ed_init}, {"9XAxK2PMwk8", ed_term}, {"M2ZF-ClLhgY", ed_open}, {"WWiGuh9XfgQ", ed_status},
    {"lhYCTQmBkds", party_init}, {"oLYkibiHqRA", party_ok}, {"3e4k2mzLkmc", party_ok}, {"kA88gbv71ao", party_register},
    {"G7KlmIYFIZc", screenshot_param},
    {"Vku4big+IYM", companion_event}, {"cE5Msy11WhU", companion_event},
    {"3e+4Iv7IJ8U", s_accept}, {"KuOmgKoqCdY", s_bind}, {"XVL8So3QJUk", s_connect}, {"pxnCmagrtao", s_listen},
    {"RenI1lL1WFk", s_name}, {"TXFFFiNldU8", s_name}, {"Ez8xjo9UF4E", s_recv}, {"fZOeZIOEmLw", s_send},
    {"qiOZEn26Kds", eawebkit_stub},
};

uintptr_t runtime_fifa14_resolve(const char *name) {
    for (size_t i = 0; i < sizeof(table) / sizeof(*table); ++i)
        if (runtime_nid_equals(name, table[i].nid)) return (uintptr_t)table[i].fn;
    return 0;
}
