/* SPDX-License-Identifier: GPL-2.0-or-later
 * ufc3: online play between friends (BB_ONLINE_SERVER=<host address>). Off by default: without
 * the variable nothing here is resolved and runtime_services.c keeps the console offline.
 *
 * With it, the game sees a PSN account that is signed in with PS Plus, a connected network, and
 * real sockets. Every host name it resolves under ea.com goes to the online server
 * (tools/ufc3_server.py, run by the player who hosts); any other name fails. Direct-IP socket
 * egress is not filtered yet. The game's HTTP requests (sceHttp) go to the same server in plain
 * HTTP. PSN web APIs (friends, invitations) stay unavailable.
 *
 * BB_NET_LOG=1 (default on in this mode): every call, for working out the online flow. */
#define _GNU_SOURCE
#include "runtime.h"
#include <ctype.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifndef _WIN32
#include <strings.h>
#else
#define strncasecmp _strnicmp
#endif
#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
typedef SOCKET HostSocket;
#define BAD_SOCKET INVALID_SOCKET
#define close_socket closesocket
#else
#include <arpa/inet.h>
#include <fcntl.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
#include <sys/uio.h>
typedef int HostSocket;
#define BAD_SOCKET (-1)
#define close_socket close
#endif

/* ---- configuration ---- */
static int online = -1;
static char server_host[256];
static uint32_t server_addr; /* network order */
static int net_log;
static uint64_t net_trace_size;
#ifndef _WIN32
/* BB_MEMGREP=text:file: while the game runs, creating "<file>.go" makes it search all of its
 * readable memory for <text> and save 16 KiB around each hit to <file> (then "<file>.go" is
 * removed). Finds data the game unpacked at run time (UI scripts) for offline analysis. */
static void *memgrep_thread(void *arg) {
    (void)arg;
    char spec[512]; snprintf(spec, sizeof spec, "%s", getenv("BB_MEMGREP"));
    char *colon = strchr(spec, ':');
    if (!colon) return NULL;
    *colon = 0;
    const char *path = colon + 1;
    char go[600]; snprintf(go, sizeof go, "%s.go", path);
    for (;;) {
        sleep(1);
        if (access(go, F_OK) != 0) continue;
        /* "<file>.go" may name the text to find instead (first line). */
        static char needle_buf[600];
        snprintf(needle_buf, sizeof needle_buf, "%s", spec);
        FILE *g = fopen(go, "r");
        if (g) {
            char line[256];
            if (fgets(line, sizeof line, g)) { line[strcspn(line, "\r\n")] = 0; if (line[0]) snprintf(needle_buf, sizeof needle_buf, "%s", line); }
            fclose(g);
        }
        const char *needle = needle_buf;
        const size_t nlen = strlen(needle);
        FILE *out = fopen(path, "wb"), *maps = fopen("/proc/self/maps", "r");
        char row[512]; int hits = 0;
        while (out && maps && fgets(row, sizeof row, maps) && hits < 400) {
            unsigned long a0, a1; char perm[5], file[256] = "";
            if (sscanf(row, "%lx-%lx %4s %*s %*s %*s %255s", &a0, &a1, perm, file) < 3 || perm[0] != 'r') continue;
            if (file[0] == '/' || file[0] == '[') continue; /* host libraries, stack, vdso */
            if (a1 - a0 > (8ul << 30)) continue;
            /* Copy through process_vm_readv: pages that are mapped but not backed fail instead of
             * faulting. Chunks overlap by the needle length so no hit is split. */
            static char chunk[(1 << 20) + 512];
            for (unsigned long at = a0; at < a1 && hits < 400; at += (1ul << 20)) {
                size_t want = a1 - at < (1ul << 20) + nlen ? a1 - at : (1ul << 20) + nlen;
                struct iovec local = {chunk, want}, remote = {(void *)at, want};
                ssize_t got = process_vm_readv(getpid(), &local, 1, &remote, 1, 0);
                if (got <= 0) continue;
                const char *p = chunk, *end = chunk + got;
                while (hits < 400 && (p = memmem(p, (size_t)(end - p), needle, nlen))) {
                    unsigned long addr = at + (unsigned long)(p - chunk);
                    unsigned long from = addr > a0 + 8192 ? addr - 8192 : a0;
                    unsigned long to = addr + 8192 < a1 ? addr + 8192 : a1;
                    static char ctx[16384 + 64];
                    struct iovec l2 = {ctx, to - from}, r2 = {(void *)from, to - from};
                    ssize_t n = process_vm_readv(getpid(), &l2, 1, &r2, 1, 0);
                    fprintf(out, "\n==== hit %d at %#lx ====\n", hits, addr);
                    if (n > 0) fwrite(ctx, 1, (size_t)n, out);
                    ++hits; p += nlen;
                }
            }
        }
        if (maps) fclose(maps);
        if (out) fclose(out);
        fprintf(stderr, "Net: memgrep: %d hits for \"%s\" saved to %s\n", hits, needle, path);
        remove(go);
    }
    return NULL;
}
#endif
static void configure(void) {
    if (online >= 0) return;
#ifndef _WIN32
    if (getenv("BB_MEMGREP")) { pthread_t t; pthread_create(&t, NULL, memgrep_thread, NULL); pthread_detach(t); }
#endif
    const char *server = getenv("BB_ONLINE_SERVER");
    online = server && *server;
    if (!online) return;
    snprintf(server_host, sizeof server_host, "%s", server);
    char *colon = strrchr(server_host, ':');
    if (colon && !strchr(colon, ']')) *colon = 0; /* a port is ignored: the server's ports are fixed */
#ifdef _WIN32
    WSADATA wsa; WSAStartup(MAKEWORD(2, 2), &wsa);
#endif
    struct in_addr a;
    if (inet_pton(AF_INET, server_host, &a) == 1) server_addr = a.s_addr;
    else {
        struct addrinfo hints = {.ai_family = AF_INET}, *res = NULL;
        if (getaddrinfo(server_host, NULL, &hints, &res) == 0 && res) {
            server_addr = ((struct sockaddr_in *)res->ai_addr)->sin_addr.s_addr;
            freeaddrinfo(res);
        }
    }
    const char *log = getenv("BB_NET_LOG");
    net_log = log && *log ? atoi(log) : 1;
    /* Players can turn on the detailed log without environment variables: a "net_log=2" line in
     * bbport.ini (BB_CONFIG). */
    const char *config = getenv("BB_CONFIG");
    FILE *ini = !(log && *log) && config ? fopen(config, "r") : NULL;
    if (ini) {
        char line[256];
        while (fgets(line, sizeof line, ini))
            if (!strncmp(line, "net_log=", 8)) net_log = atoi(line + 8);
        fclose(ini);
    }
    const char *trace = getenv("BB_NET_TRACE_SIZE");
    net_trace_size = trace && *trace ? strtoull(trace, NULL, 0) : 0;
    char text[INET_ADDRSTRLEN] = "?";
    inet_ntop(AF_INET, &server_addr, text, sizeof text);
    printf("Online: server %s (%s); PSN simulated (signed in, PS Plus); only *.ea.com is resolved\n",
           server_host, text);
    if (net_log > 1) printf("Net: log level %d\n", net_log);
}
#define LOG(...) do { if (net_log) { printf("Net: " __VA_ARGS__); putchar('\n'); } } while (0)

/* ---- PS4 network errors: 0x80410100 | errno (BSD numbers), errno also in sceNetErrnoLoc ---- */
static __thread int32_t net_errno_value;
static ABI int32_t *net_errno_loc(void) { return &net_errno_value; }
static int32_t fail(int ps_errno) { net_errno_value = ps_errno; return (int32_t)(0x80410100u | (uint32_t)ps_errno); }
static int host_errno(void) {
#ifdef _WIN32
    switch (WSAGetLastError()) {
    case WSAEWOULDBLOCK: return 35; case WSAEINPROGRESS: return 36; case WSAEALREADY: return 37;
    case WSAENOTSOCK: return 38; case WSAEMSGSIZE: return 40; case WSAEADDRINUSE: return 48;
    case WSAEADDRNOTAVAIL: return 49; case WSAENETDOWN: return 50; case WSAENETUNREACH: return 51;
    case WSAECONNABORTED: return 53; case WSAECONNRESET: return 54; case WSAENOBUFS: return 55;
    case WSAEISCONN: return 56; case WSAENOTCONN: return 57; case WSAETIMEDOUT: return 60;
    case WSAECONNREFUSED: return 61; case WSAEHOSTUNREACH: return 65; case WSAEINVAL: return 22;
    case WSAEBADF: return 9; case WSAEINTR: return 4; default: return 22;
    }
#else
    switch (errno) {
    case EAGAIN: return 35; case EINPROGRESS: return 36; case EALREADY: return 37;
    case ENOTSOCK: return 38; case EMSGSIZE: return 40; case EADDRINUSE: return 48;
    case EADDRNOTAVAIL: return 49; case ENETDOWN: return 50; case ENETUNREACH: return 51;
    case ECONNABORTED: return 53; case ECONNRESET: return 54; case ENOBUFS: return 55;
    case EISCONN: return 56; case ENOTCONN: return 57; case ETIMEDOUT: return 60;
    case ECONNREFUSED: return 61; case EHOSTUNREACH: return 65; case EPIPE: return 32;
    case EINVAL: return 22; case EBADF: return 9; case EINTR: return 4; default: return 22;
    }
#endif
}

/* ---- sockets: PS4 ids (1..MAX_SOCKETS-1) over host sockets ---- */
#define MAX_SOCKETS 256
typedef struct P2pPort P2pPort;
typedef struct P2pPacket P2pPacket;
typedef struct {
    int used, type, nonblocking; HostSocket s; char name[32];
    P2pPort *p2p;
    P2pPacket *head, *tail;
    size_t queued_bytes; unsigned queued_packets;
    uint16_t vport;
    int connected, shutdown_flags;
    int connecting; /* TCP connect returned EINPROGRESS and has not been seen to finish yet */
    int deferred; uint64_t deferred_at; struct sockaddr_in deferred_to; /* BB_NET_TEST_CONNECT_DELAY_MS */
    unsigned char peer[16];
} Socket;
static Socket sockets[MAX_SOCKETS];
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static Socket *get_socket(int id) { return id > 0 && id < MAX_SOCKETS && sockets[id].used ? &sockets[id] : NULL; }

/* PS4 sockaddr_in: u8 len, u8 family, u16 port, u32 addr, u16 vport, char zero[6]. */
typedef struct { uint8_t len, family; uint16_t port; uint32_t addr; uint16_t vport; char zero[6]; } PsSockaddrIn;
static void to_host(const void *ps, struct sockaddr_in *h) {
    const PsSockaddrIn *a = ps;
    memset(h, 0, sizeof *h);
    h->sin_family = AF_INET; h->sin_port = a->port; h->sin_addr.s_addr = a->addr;
}
static void to_ps(const struct sockaddr_in *h, void *ps, uint32_t *len) {
    PsSockaddrIn a = {.len = sizeof a, .family = 2, .port = h->sin_port, .addr = h->sin_addr.s_addr};
    if (ps) memcpy(ps, &a, sizeof a);
    if (len) *len = sizeof a;
}
static const char *addr_text(const void *ps) {
    static __thread char text[48];
    const PsSockaddrIn *a = ps;
    char ip[INET_ADDRSTRLEN] = "?";
    if (a) inet_ntop(AF_INET, &a->addr, ip, sizeof ip);
    snprintf(text, sizeof text, "%s:%u", ip, a ? ntohs(a->port) : 0);
    return text;
}

/* The server runs as a normal user: ports below 1024 on it (443, 80) are reached at +40000. */
static void remap_port(struct sockaddr_in *h) {
    if (h->sin_addr.s_addr == server_addr && ntohs(h->sin_port) < 1024)
        h->sin_port = htons((uint16_t)(ntohs(h->sin_port) + 40000));
}
#include "runtime_net_p2p.h"
static ABI int32_t net_init(void) { configure(); return 0; }
static ABI int32_t net_term(void) { return 0; }
static ABI int32_t net_socket(const char *name, int family, int type, int protocol) {
    (void)family;
    const int stream = type == 1 || type == 10; /* STREAM, STREAM_P2P */
    HostSocket s = socket(AF_INET, stream ? SOCK_STREAM : SOCK_DGRAM, stream ? IPPROTO_TCP : IPPROTO_UDP);
    if (s == BAD_SOCKET) return fail(host_errno());
    pthread_mutex_lock(&lock);
    int id = 0;
    for (int i = 1; i < MAX_SOCKETS; ++i) if (!sockets[i].used) { id = i; break; }
    if (id) sockets[id] = (Socket){.used = 1, .type = type, .s = s};
    if (id) snprintf(sockets[id].name, sizeof sockets[id].name, "%s", name ? name : "");
    pthread_mutex_unlock(&lock);
    if (!id) { close_socket(s); return fail(24); }
    LOG("socket \"%s\" type %d proto %d -> %d", name ? name : "", type, protocol, id);
    return id;
}
static ABI int32_t net_close(int id) {
    pthread_mutex_lock(&lock);
    Socket *k = get_socket(id);
    if (k) {
        if (k->p2p) p2p_release_locked(k);
        else close_socket(k->s);
        k->used = 0;
    }
    pthread_mutex_unlock(&lock);
    LOG("close %d", id);
    return k ? 0 : fail(9);
}
static uint32_t local_address(void);
static ABI int32_t net_bind(int id, const void *addr, uint32_t len) {
    Socket *k = get_socket(id); if (!k || !addr) return fail(9);
    if (len < sizeof(PsSockaddrIn)) return fail(22);
    if (k->type == 6) return p2p_bind(id, addr);
    struct sockaddr_in h; to_host(addr, &h);
    /* The game binds to the address netctl reported; listen on every interface instead so the
     * local server (loopback) and the other player (LAN) both reach the socket. */
    const char *fixed = getenv("BB_LOCAL_ADDRESS");
    if (h.sin_addr.s_addr == local_address() && !(fixed && *fixed)) h.sin_addr.s_addr = htonl(INADDR_ANY);
    const int r = bind(k->s, (struct sockaddr *)&h, sizeof h);
    LOG("bind %d %s -> %d", id, addr_text(addr), r);
    return r == 0 ? 0 : fail(host_errno());
}
static ABI int32_t net_listen(int id, int backlog) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    LOG("listen %d", id);
    return listen(k->s, backlog) == 0 ? 0 : fail(host_errno());
}
static ABI int32_t net_accept(int id, void *addr, uint32_t *len) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    struct sockaddr_in h; socklen_t hl = sizeof h;
    HostSocket s = accept(k->s, (struct sockaddr *)&h, &hl);
    if (s == BAD_SOCKET) return fail(host_errno());
    pthread_mutex_lock(&lock);
    int nid = 0;
    for (int i = 1; i < MAX_SOCKETS; ++i) if (!sockets[i].used) { nid = i; break; }
    if (nid) sockets[nid] = (Socket){.used = 1, .type = k->type, .s = s};
    pthread_mutex_unlock(&lock);
    if (!nid) { close_socket(s); return fail(24); }
    to_ps(&h, addr, len);
    LOG("accept %d -> %d from %s", id, nid, addr_text(addr));
    return nid;
}
static ABI int32_t net_connect(int id, const void *addr, uint32_t len) {
    Socket *k = get_socket(id); if (!k || !addr) return fail(9);
    if (len < sizeof(PsSockaddrIn)) return fail(22);
    if (k->type == 6) {
        int r = p2p_autobind(id);
        if (r) return r;
        pthread_mutex_lock(&lock);
        memcpy(k->peer, addr, sizeof k->peer); k->connected = 1;
        pthread_mutex_unlock(&lock);
        return 0;
    }
    struct sockaddr_in h; to_host(addr, &h);
    remap_port(&h);
    /* Testing: BB_NET_TEST_CONNECT_DELAY_MS=N holds a nonblocking TCP connect pending for N ms
     * before it is really made, like a server across the internet (loopback connects at once). */
    static int test_delay_ms = -1;
    if (test_delay_ms < 0) { const char *d = getenv("BB_NET_TEST_CONNECT_DELAY_MS"); test_delay_ms = d ? atoi(d) : 0; }
    if (test_delay_ms > 0 && k->nonblocking && (k->type == 1 || k->type == 10)) {
        k->deferred = 1; k->deferred_to = h;
        k->deferred_at = platform_monotonic_ns() + (uint64_t)test_delay_ms * 1000000;
        k->connecting = 1;
        LOG("connect %d %s -> in progress (held %d ms for testing)", id, addr_text(addr), test_delay_ms);
        return fail(36);
    }
    const int r = connect(k->s, (struct sockaddr *)&h, sizeof h);
    const int e = r == 0 ? 0 : host_errno();
    LOG("connect %d %s -> %s", id, addr_text(addr), r == 0 ? "ok" : e == 36 || e == 35 ? "in progress" : "error");
    if (r == 0) return 0;
    if (e == 35 || e == 36) k->connecting = 1;
    return fail(e == 35 ? 36 : e); /* non-blocking connect: EINPROGRESS */
}
/* A connect held by BB_NET_TEST_CONNECT_DELAY_MS: made for real once its time has come.
 * Returns 1 while it is still held. */
static int deferred_pending(Socket *k) {
    if (!k->deferred) return 0;
    if (platform_monotonic_ns() < k->deferred_at) return 1;
    k->deferred = 0;
    connect(k->s, (struct sockaddr *)&k->deferred_to, sizeof k->deferred_to);
    return 0;
}
/* A nonblocking TCP connect still in progress. The PS4 (FreeBSD) TCP accepts send() at once and
 * transmits the data when the handshake completes, and recv() answers EAGAIN; Windows fails both
 * with WSAENOTCONN. DirtySock sends its HTTP request right after connect: on one PC the connect
 * is instant, but between PCs (Radmin, ~150 ms) the request was lost and the server timed out.
 * Returns 0 once connected, 35 (EAGAIN) while still connecting after wait_ms, or the PS4 errno of
 * the failed connect. */
static int connect_settled(Socket *k, int wait_ms) {
    if (!k->connecting) return 0;
    while (deferred_pending(k)) {
        if (wait_ms <= 0) return 35;
        platform_sleep_ns(5000000); wait_ms -= 5;
    }
#ifdef _WIN32
    WSAPOLLFD fd = {.fd = k->s, .events = POLLOUT};
    const int r = WSAPoll(&fd, 1, wait_ms);
#else
    struct pollfd fd = {.fd = k->s, .events = POLLOUT};
    const int r = poll(&fd, 1, wait_ms);
#endif
    if (r == 0) return 35;
    int pending = 0; socklen_t length = sizeof pending;
    if (r < 0 || getsockopt(k->s, SOL_SOCKET, SO_ERROR, (char *)&pending, &length)) return host_errno();
    k->connecting = 0;
    if (!pending) return 0;
#ifdef _WIN32
    WSASetLastError(pending);
#else
    errno = pending;
#endif
    return host_errno();
}
static int host_flags(int flags) {
    int f = 0;
    if (flags & 0x2) f |= MSG_PEEK;
#ifndef _WIN32
    if (flags & 0x80) f |= MSG_DONTWAIT;
    if (flags & 0x40) f |= MSG_WAITALL;
    f |= MSG_NOSIGNAL;
#endif
    return f;
}
/* BB_NET_LOG=3: the first bytes of each datagram (peer-to-peer game traffic), in hex. */
static void log_bytes(const char *what, const void *data, size_t size) {
    char hex[3 * 96 + 1]; size_t n = size < 96 ? size : 96;
    for (size_t i = 0; i < n; ++i) snprintf(hex + 3 * i, 4, "%02x ", ((const uint8_t *)data)[i]);
    hex[3 * n] = 0;
    LOG("  %s data (%zu): %s", what, size, hex);
}
/* BB_NET_TRACE_SIZE=N: print guest callers of UDP datagrams exactly N bytes long. */
__attribute__((noinline)) static void net_trace_stack(const char *what, int id, size_t size, const void *peer) {
    if (!net_trace_size || size != net_trace_size) return;
    const uintptr_t lo = 0x800000000ull, hi = lo + 0x50d96dcull;
    const uintptr_t top = platform_thread_stack_top();
    const uintptr_t *sp = (const uintptr_t *)__builtin_frame_address(0);
    char line[1400] = {0}; int n = 0, found = 0;
    for (int i = 0; i < 20000 && (uintptr_t)(sp + i + 1) <= top && found < 36 && n < (int)sizeof line - 24; ++i) {
        if (sp[i] >= lo && sp[i] < hi) {
            n += snprintf(line + n, sizeof line - (size_t)n, " +%#lx", (unsigned long)(sp[i] - lo));
            ++found;
        }
    }
    LOG("trace: UDP %s socket %d peer %s size %zu guest return addresses:%s",
        what, id, peer ? addr_text(peer) : "-", size, found ? line : " (none)");
}
/* BB_NET_TRAP=comp:cmd (hex): when the game sends that Blaze request, log the return addresses
 * into the game's code still on this thread's stack (guest offsets), to find the caller. */
static void net_trap(const void *buf, uint64_t size) {
    static int comp = -1, cmd = -1;
    if (comp == -1) {
        const char *t = getenv("BB_NET_TRAP");
        if (!t || sscanf(t, "%x:%x", (unsigned *)&comp, (unsigned *)&cmd) != 2) comp = -2;
    }
    if (comp < 0 || size < 16) return;
    const uint8_t *b = buf;
    int hit = 0;
    for (uint64_t i = 0; i + 16 <= size && !hit; ++i)
        hit = b[i + 6] == (comp >> 8 & 0xff) && b[i + 7] == (comp & 0xff) && b[i + 8] == (cmd >> 8 & 0xff) &&
              b[i + 9] == (cmd & 0xff) && (b[i + 13] >> 5) == 0 && b[i] == 0 && b[i + 1] == 0;
    if (!hit) return;
    const uintptr_t lo = 0x800000000ull, hi = 0x800000000ull + 0x50d96dcull;
    const uintptr_t top = platform_thread_stack_top();
    const uintptr_t *sp = (const uintptr_t *)__builtin_frame_address(0);
    char line[2048]; int n = 0, found = 0;
    for (int i = 0; i < 20000 && (uintptr_t)(sp + i + 1) <= top && found < 60 && n < (int)sizeof line - 24; ++i)
        if (sp[i] >= lo && sp[i] < hi) { n += snprintf(line + n, sizeof line - n, " +%#lx", (unsigned long)(sp[i] - lo)); ++found; }
    LOG("trap: Blaze %x:%x sent; game return addresses on the stack:%s", comp, cmd, line);
#ifndef _WIN32
    /* BB_NET_TRAP_DUMP=file: also save the game image as it is now (initialized reflection tables,
     * game state), readable regions only, for offline analysis. Once. */
    static int dumped;
    const char *path = getenv("BB_NET_TRAP_DUMP");
    if (path && !dumped) {
        dumped = 1;
        FILE *out = fopen(path, "wb"), *maps = fopen("/proc/self/maps", "r");
        const uintptr_t end = lo + 0x2e3a000ull;
        char row[256];
        uintptr_t at = lo;
        static const char zero[4096];
        while (out && maps && fgets(row, sizeof row, maps)) {
            unsigned long a0, a1; char perm[5];
            if (sscanf(row, "%lx-%lx %4s", &a0, &a1, perm) != 3 || a1 <= lo || a0 >= end) continue;
            if (a0 < lo) a0 = lo;
            if (a1 > end) a1 = end;
            for (; at < a0; at += 4096) fwrite(zero, 1, 4096, out);
            if (perm[0] == 'r') fwrite((const void *)a0, 1, a1 - a0, out);
            else for (uintptr_t z = a0; z < a1; z += 4096) fwrite(zero, 1, 4096, out);
            at = a1;
        }
        if (maps) fclose(maps);
        if (out) fclose(out);
        LOG("trap: game image saved to %s", path);
    }
#endif
}
static ABI int32_t net_send(int id, const void *buf, uint64_t size, int flags) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    net_trap(buf, size);
    if (k->type == 6) return p2p_send(id, buf, size, flags, NULL);
    if (k->connecting) {
        int e = connect_settled(k, 0);
        if (e == 35) {
            /* FreeBSD queues the data until the handshake completes: wait for it here instead.
             * BB_NET_TEST_NO_CONNECT_WAIT=1 keeps the old behavior (Windows: WSAENOTCONN), for tests. */
            static int no_wait = -1, noted;
            if (no_wait < 0) no_wait = getenv("BB_NET_TEST_NO_CONNECT_WAIT") != NULL;
            if (noted++ < 20) LOG("send %d: %llu bytes while the connect is still in progress", id, (unsigned long long)size);
            e = no_wait ? 0 : connect_settled(k, 10000);
        }
        if (e) { LOG("send %d: connect did not complete (errno %d)", id, e); return fail(e); }
    }
    const long r = send(k->s, buf, (int)size, host_flags(flags));
    if (net_log > 1) LOG("send %d %llu -> %ld", id, (unsigned long long)size, r);
    if (net_log > 1 && size > 8 && (!memcmp(buf, "GET ", 4) || !memcmp(buf, "POST ", 5) || !memcmp(buf, "PUT ", 4))) {
        const char *b = buf; size_t n = 0;
        while (n < size && n < 120 && b[n] != '\r' && b[n] != '\n') ++n;
        LOG("send %d http: %.*s", id, (int)n, b);
    }
    return r >= 0 ? (int32_t)r : fail(host_errno());
}
static ABI int32_t net_sendto(int id, const void *buf, uint64_t size, int flags, const void *addr, uint32_t len) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    if (addr && len < sizeof(PsSockaddrIn)) return fail(22);
    if (k->type == 6) return p2p_send(id, buf, size, flags, addr);
    if (k->type == 2) net_trace_stack("send", id, (size_t)size, addr);
    if (k->connecting && !addr) {
        const int e = connect_settled(k, 10000);
        if (e) return fail(e);
    }
    struct sockaddr_in h;
    long r;
    if (addr) { to_host(addr, &h); r = sendto(k->s, buf, (int)size, host_flags(flags), (struct sockaddr *)&h, sizeof h); }
    else r = send(k->s, buf, (int)size, host_flags(flags));
    if (net_log > 1) LOG("sendto %d %s %llu -> %ld", id, addr ? addr_text(addr) : "-", (unsigned long long)size, r);
    if (net_log > 2 && r > 0) log_bytes("sendto", buf, (size_t)r);
    return r >= 0 ? (int32_t)r : fail(host_errno());
}
static ABI int32_t net_recv(int id, void *buf, uint64_t size, int flags) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    if (k->type == 6) return p2p_recv(id, buf, size, flags, NULL, NULL);
    if (k->connecting && !getenv("BB_NET_TEST_NO_CONNECT_WAIT")) {
        const int e = connect_settled(k, k->nonblocking || (flags & 0x80) ? 0 : 10000);
        if (e) return fail(e); /* 35 = EAGAIN while the handshake is still running */
    }
    const long r = recv(k->s, buf, (int)size, host_flags(flags));
    if (net_log > 1 && r != -1) LOG("recv %d %llu -> %ld", id, (unsigned long long)size, r);
    return r >= 0 ? (int32_t)r : fail(host_errno());
}
static ABI int32_t net_recvfrom(int id, void *buf, uint64_t size, int flags, void *addr, uint32_t *len) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    if (k->type == 6) return p2p_recv(id, buf, size, flags, addr, len);
    struct sockaddr_in h; socklen_t hl = sizeof h;
    const long r = recvfrom(k->s, buf, (int)size, host_flags(flags), (struct sockaddr *)&h, &hl);
    if (r < 0) return fail(host_errno());
    to_ps(&h, addr, len);
    if (k->type == 2) net_trace_stack("recv", id, (size_t)r, addr);
    if (net_log > 1) LOG("recvfrom %d %s -> %ld", id, addr_text(addr), r);
    if (net_log > 2 && r > 0) log_bytes("recvfrom", buf, (size_t)r);
    return (int32_t)r;
}
static ABI int32_t net_shutdown(int id, int how) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    if (how < 0 || how > 2) return fail(22);
    if (k->type == 6) {
        pthread_mutex_lock(&lock);
        k->shutdown_flags |= how == 0 ? 1 : how == 1 ? 2 : 3;
        pthread_mutex_unlock(&lock);
        return 0;
    }
    return shutdown(k->s, how) == 0 ? 0 : fail(host_errno());
}
static int set_nonblocking(Socket *k, int on) {
    k->nonblocking = on;
    if (k->p2p) return 0; /* shared transport stays nonblocking; NBIO belongs to the virtual socket */
#ifdef _WIN32
    u_long v = on ? 1 : 0;
    return ioctlsocket(k->s, FIONBIO, &v);
#else
    const int f = fcntl(k->s, F_GETFL, 0);
    return fcntl(k->s, F_SETFL, on ? f | O_NONBLOCK : f & ~O_NONBLOCK);
#endif
}
static ABI int32_t net_setsockopt(int id, int level, int name, const void *value, uint32_t len) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    const int v = value && len >= 4 ? *(const int *)value : 0;
    int r = 0;
    if (level == 0xffff) {
        switch (name) {
        case 0x1200: r = set_nonblocking(k, v != 0); break;                                   /* NBIO */
        case 0x4: r = setsockopt(k->s, SOL_SOCKET, SO_REUSEADDR, (const char *)&v, sizeof v); break;
        case 0x20: r = setsockopt(k->s, SOL_SOCKET, SO_BROADCAST, (const char *)&v, sizeof v); break;
        case 0x1001: r = setsockopt(k->s, SOL_SOCKET, SO_SNDBUF, (const char *)&v, sizeof v); break;
        case 0x1002: r = setsockopt(k->s, SOL_SOCKET, SO_RCVBUF, (const char *)&v, sizeof v); break;
        case 0x8: r = setsockopt(k->s, SOL_SOCKET, SO_KEEPALIVE, (const char *)&v, sizeof v); break;
        default: break; /* timeouts, crypto, priority, name: accepted, not applied */
        }
    } else if (level == 6 && name == 1) {
        r = setsockopt(k->s, IPPROTO_TCP, TCP_NODELAY, (const char *)&v, sizeof v);
    }
    LOG("setsockopt %d level %#x opt %#x = %d -> %d", id, level, name, v, r);
    return r == 0 ? 0 : fail(host_errno());
}
static ABI int32_t net_getsockopt(int id, int level, int name, void *value, uint32_t *len) {
    Socket *k = get_socket(id); if (!k || !value) return fail(9);
    int v = 0;
    if (level == 0xffff && name == 0x1007) { /* SO_ERROR */
        int e = 0; socklen_t el = sizeof e;
        getsockopt(k->s, SOL_SOCKET, SO_ERROR, (char *)&e, &el);
        if (e) {
#ifdef _WIN32
            WSASetLastError(e);
#else
            errno = e;
#endif
            v = host_errno();
        }
    } else if (level == 0xffff && name == 0x1008) v = k->type == 1 || k->type == 10 ? 1 : 2;
    else if (level == 0xffff && name == 0x1200) v = k->nonblocking;
    if (net_log > 1) LOG("getsockopt %d level %#x opt %#x -> %d", id, level, name, v);
    *(int *)value = v;
    if (len) *len = 4;
    return 0;
}
static ABI int32_t net_getsockname(int id, void *addr, uint32_t *len) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    struct sockaddr_in h; socklen_t hl = sizeof h;
    if (getsockname(k->s, (struct sockaddr *)&h, &hl) != 0) return fail(host_errno());
    to_ps(&h, addr, len);
    if (k->p2p && addr) ((PsSockaddrIn *)addr)->vport = htons(k->vport);
    return 0;
}
static ABI int32_t net_getpeername(int id, void *addr, uint32_t *len) {
    Socket *k = get_socket(id); if (!k) return fail(9);
    if (k->type == 6) {
        if (!k->connected) return fail(57);
        if (addr) memcpy(addr, k->peer, sizeof k->peer);
        if (len) *len = sizeof k->peer;
        return 0;
    }
    struct sockaddr_in h; socklen_t hl = sizeof h;
    if (getpeername(k->s, (struct sockaddr *)&h, &hl) != 0) {
        const int e = host_errno();
        if (net_log > 1) LOG("getpeername %d -> errno %d", id, e);
        return fail(e);
    }
    to_ps(&h, addr, len);
    if (net_log > 1) LOG("getpeername %d -> ok", id);
    return 0;
}
static ABI int32_t net_abort(int id, int flags) { (void)flags; LOG("abort %d", id); return 0; }

/* ---- epoll over poll(): PS4 event {u32 events, pad; u64 ident; u64 data} ---- */
#define MAX_EPOLLS 32
#define MAX_WATCH 64
typedef struct { uint32_t events, pad; uint64_t ident, data; } PsEpollEvent;
typedef struct { int used; int count; struct { int id; uint32_t events; uint64_t data; } watch[MAX_WATCH]; } Epoll;
static Epoll epolls[MAX_EPOLLS];
/* Resolver ids (see resolver_create): their own range, never a socket's. */
#define RESOLVER_ID_BASE 0x10000
static int is_resolver_id(int id) { return id >= RESOLVER_ID_BASE && id < RESOLVER_ID_BASE + 0x10000; }
static ABI int32_t net_epoll_create(const char *name, int flags) {
    (void)flags;
    pthread_mutex_lock(&lock);
    int id = 0;
    for (int i = 1; i < MAX_EPOLLS; ++i) if (!epolls[i].used) { id = i; break; }
    if (id) epolls[id] = (Epoll){.used = 1};
    pthread_mutex_unlock(&lock);
    if (net_log > 1) LOG("epoll create \"%s\" -> %d", name ? name : "", id);
    return id ? id : fail(24);
}
static ABI int32_t net_epoll_destroy(int id) {
    if (id > 0 && id < MAX_EPOLLS) epolls[id].used = 0;
    return 0;
}
static ABI int32_t net_epoll_control(int eid, int op, int id, const PsEpollEvent *event) {
    if (eid <= 0 || eid >= MAX_EPOLLS || !epolls[eid].used) return fail(9);
    Epoll *e = &epolls[eid];
    pthread_mutex_lock(&lock);
    int at = -1;
    for (int i = 0; i < e->count; ++i) if (e->watch[i].id == id) at = i;
    int r = 0;
    if (op == 1 || op == 2) { /* ADD, MOD */
        if (at < 0) { if (e->count >= MAX_WATCH) r = fail(24); else at = e->count++; }
        if (at >= 0 && event) { e->watch[at].id = id; e->watch[at].events = event->events; e->watch[at].data = event->data; }
    } else if (op == 3 && at >= 0) {
        e->watch[at] = e->watch[--e->count];
    }
    pthread_mutex_unlock(&lock);
    if (net_log > 1) LOG("epoll %d op %d socket %d events %#x", eid, op, id, event ? event->events : 0);
    return r;
}
static ABI int32_t net_epoll_wait(int eid, PsEpollEvent *events, int max, int timeout_us) {
    if (eid <= 0 || eid >= MAX_EPOLLS || !epolls[eid].used || !events || max <= 0) return fail(22);
    uint64_t deadline = timeout_us < 0 ? UINT64_MAX : platform_monotonic_ns() + (uint64_t)timeout_us * 1000;
    for (;;) {
#ifdef _WIN32
        WSAPOLLFD fds[MAX_WATCH];
#else
        struct pollfd fds[MAX_WATCH];
#endif
        int ids[MAX_WATCH]; uint64_t data[MAX_WATCH]; uint32_t wants[MAX_WATCH];
        int n = 0, queued = 0, has_p2p = 0;
        PsEpollEvent resolved[MAX_WATCH]; int nresolved = 0; /* resolver ids: ready at once */
        pthread_mutex_lock(&lock);
        Epoll *e = &epolls[eid];
        if (!e->used) { pthread_mutex_unlock(&lock); return fail(9); }
        for (int i = 0; i < e->count; ++i) {
            if (is_resolver_id(e->watch[i].id)) {
                resolved[nresolved++] = (PsEpollEvent){.events = 1, .ident = (uint64_t)e->watch[i].id,
                                                       .data = e->watch[i].data};
                continue;
            }
            Socket *k = get_socket(e->watch[i].id);
            if (!k) continue;
            if (deferred_pending(k)) { has_p2p = 1; continue; } /* held connect (tests): look again soon */
            if (k->p2p) {
                has_p2p = 1;
                p2p_pump_locked(k->p2p);
            }
            fds[n].fd = k->s;
            wants[n] = e->watch[i].events;
            if (k->p2p && k->head && (wants[n] & 1)) queued = 1;
            fds[n].events = (short)(((wants[n] & 1) ? POLLIN : 0) | ((wants[n] & 2) ? POLLOUT : 0));
            fds[n].revents = 0;
            ids[n] = e->watch[i].id; data[n] = e->watch[i].data; ++n;
        }
        pthread_mutex_unlock(&lock);
        uint64_t now = platform_monotonic_ns();
        int ms = deadline == UINT64_MAX ? -1 : now >= deadline ? 0 :
            (int)((deadline - now + 999999) / 1000000);
        if (queued || nresolved) ms = 0;
        else if (has_p2p && (ms < 0 || ms > 10)) ms = 10;
        int r = 0;
        if (n) {
#ifdef _WIN32
            r = WSAPoll(fds, (ULONG)n, ms);
#else
            r = poll(fds, (nfds_t)n, ms);
#endif
        } else {
            if (ms < 0 || ms > 10) ms = 10;
            if (ms) platform_sleep_ns((uint64_t)ms * 1000000);
        }
        if (r < 0) return fail(host_errno());
        int out = 0;
        for (int i = 0; i < nresolved && out < max; ++i) events[out++] = resolved[i];
        pthread_mutex_lock(&lock);
        for (int i = 0; i < n && out < max; ++i) {
            Socket *k = get_socket(ids[i]);
            if (!k || k->s != fds[i].fd) continue;
            uint32_t ev = 0;
            if (k->p2p) {
                p2p_pump_locked(k->p2p);
                if (k->head && (wants[i] & 1)) ev |= 1;
            } else if (fds[i].revents & POLLIN) ev |= 1;
            if (fds[i].revents & POLLOUT) ev |= 2;
            if (fds[i].revents & POLLERR) ev |= 8;
            if (fds[i].revents & POLLHUP) ev |= 0x10;
            if (k->connecting) {
                /* Diagnostics for connects across the internet (BB_NET_LOG=2 / net_log=2). */
                if (net_log > 1) LOG("epoll %d: socket %d connecting, wants %#x, revents %#x -> events %#x",
                                     eid, ids[i], wants[i], (unsigned)fds[i].revents, ev);
                if ((ev & 2) && !(ev & 8)) k->connecting = 0;
            }
            if (ev) events[out++] = (PsEpollEvent){.events = ev, .ident = (uint64_t)ids[i], .data = data[i]};
        }
        pthread_mutex_unlock(&lock);
        if (out || (deadline != UINT64_MAX && platform_monotonic_ns() >= deadline)) return out;
    }
}
static ABI int32_t net_epoll_abort(int eid, int flags) { (void)eid; (void)flags; return 0; }

/* ---- resolver: *.ea.com (and the server's own name) -> the server; anything else fails ---- */
static int ends_with(const char *s, const char *suffix) {
    const size_t a = strlen(s), b = strlen(suffix);
    if (a < b) return 0;
    for (size_t i = 0; i < b; ++i) if (tolower((unsigned char)s[a - b + i]) != tolower((unsigned char)suffix[i])) return 0;
    return 1;
}
static int32_t resolver_error;
/* fifa14: DirtySock resolves asynchronously: StartNtoa, then the resolver id goes into an epoll
 * and the lookup is done when sceNetEpollWait reports it. Resolver ids get their own range (not
 * a socket's), and an epoll reports them readable at once (the answer here is immediate). */
static int32_t next_resolver = RESOLVER_ID_BASE + 1;
static ABI int32_t resolver_create(const char *name, int pool, int flags) {
    (void)name; (void)pool; (void)flags;
    int32_t id = __atomic_fetch_add(&next_resolver, 1, __ATOMIC_RELAXED);
    if (next_resolver >= RESOLVER_ID_BASE + 0x10000) next_resolver = RESOLVER_ID_BASE + 1;
    return id;
}
static ABI int32_t resolver_destroy(int id) { (void)id; return 0; }
static ABI int32_t resolver_ntoa(int id, const char *host, uint32_t *addr, int timeout, int retry, int flags) {
    (void)id; (void)timeout; (void)retry; (void)flags;
    if (!host || !addr) return fail(22);
    struct in_addr literal;
    if (inet_pton(AF_INET, host, &literal) == 1) { *addr = literal.s_addr; resolver_error = 0; return 0; }
    /* fifa14: at start-up its connection check looks up the bare name "ut" (Ultimate Team):
     * names without a domain (never a real Internet host) also go to the server. */
    if (ends_with(host, ".ea.com") || ends_with(host, ".ea.net") || !strcmp(host, server_host) ||
        (*host && !strchr(host, '.'))) {
        *addr = server_addr;
        resolver_error = 0;
        LOG("resolve %s -> online server", host);
        return 0;
    }
    LOG("resolve %s -> refused (only ea.com goes to the online server; asked by guest +%#llx)", host,
        (unsigned long long)((uintptr_t)__builtin_return_address(0) - 0x800000000ull));
    resolver_error = (int32_t)0x804101e2; /* RESOLVER_ENODNS */
    net_errno_value = 0xe2;
    return resolver_error;
}
static ABI int32_t resolver_aton(int id, const uint32_t *addr, char *host, int size, int timeout, int retry, int flags) {
    (void)id; (void)timeout; (void)retry; (void)flags;
    if (!addr || !host || size <= 0) return fail(22);
    inet_ntop(AF_INET, addr, host, (socklen_t)size);
    return 0;
}
static ABI int32_t resolver_get_error(int id, int32_t *result) { (void)id; if (result) *result = resolver_error; return 0; }
static ABI int32_t resolver_abort(int id, int flags) { (void)id; (void)flags; return 0; }

/* ---- NetCtl: connected, with the address of the interface that reaches the server ---- */
static uint32_t route_source(uint32_t to) { /* the interface address a datagram to `to` leaves from */
    uint32_t source = 0;
    HostSocket s = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    struct sockaddr_in h = {.sin_family = AF_INET, .sin_port = htons(9), .sin_addr.s_addr = to};
    if (s != BAD_SOCKET && connect(s, (struct sockaddr *)&h, sizeof h) == 0) { /* sends nothing */
        socklen_t hl = sizeof h;
        if (getsockname(s, (struct sockaddr *)&h, &hl) == 0) source = h.sin_addr.s_addr;
    }
    if (s != BAD_SOCKET) close_socket(s);
    return source;
}
static int is_loopback(uint32_t a) { return (ntohl(a) >> 24) == 127; }
static uint32_t local_address(void) {
    /* The address the other player reaches this PC at. With the server on this PC (127.0.0.1)
     * that is the LAN interface, not loopback; the game announces it to the peer. */
    static uint32_t cached;
    if (cached) return cached;
    /* BB_LOCAL_ADDRESS (two copies on one PC: 127.0.0.<n>): the address this copy announces and
     * binds its game sockets to, so each copy has its own (same ports, different addresses). */
    const char *fixed = getenv("BB_LOCAL_ADDRESS");
    if (fixed && *fixed && inet_pton(AF_INET, fixed, &cached) == 1) return cached;
    cached = route_source(server_addr);
    if (!cached || is_loopback(cached)) {
        const uint32_t lan = route_source(htonl(0xc0a80101)); /* any LAN route: 192.168.1.1 */
        if (lan && !is_loopback(lan)) cached = lan;
    }
    if (!cached) cached = htonl(0x7f000001);
    return cached;
}
static ABI int32_t netctl_init(void) {
    configure();
    /* BB_FIFA_DEBUGPRINT=1: turn on fifa14's own debug prints (0x408d70 prints while the int at
     * 0x3554284 is set; they reach the log through the guest's stdout). */
    const char *dbg = getenv("BB_FIFA_DEBUGPRINT");
    if (dbg && *dbg == '1') { *(volatile int32_t *)(uintptr_t)(0x800000000ull + 0x3554284) = 1; LOG("fifa14 debug prints on"); }
    return 0;
}
static ABI int32_t netctl_term(void) { return 0; }
static ABI int32_t netctl_state(int32_t *state) { if (!state) return (int32_t)0x80412107; *state = 3; return 0; } /* IPOBTAINED */
/* fifa14's debug print (0x408d70) formats into a buffer and calls printf(buffer): with the
 * prints on, the game's printf import (GOT 0x3552400) points here and the text goes to the log. */
static ABI int32_t fifa14_debug_printf(const char *text) {
    if (!text) return 0;
    size_t n = strlen(text);
    LOG("Game: %.*s", (int)(n && text[n - 1] == '\n' ? n - 1 : n), text);
    return (int32_t)n;
}
/* fifa14's UI (Apt) trace(): 0x103edae calls the host debug printf at 0x3ab4e10+0x48 (0x77d960,
 * which feeds a log channel nobody reads) with ("AptTrace: %s\n", text). Any other format is
 * logged as is, without reading its arguments. */
static ABI int32_t fifa14_apt_trace(const char *format, const char *text) {
    if (!format) return 0;
    if (strcmp(format, "AptTrace: %s\n") != 0 || !text) text = format;
    size_t n = strlen(text);
    LOG("Apt: %.*s", (int)(n && text[n - 1] == '\n' ? n - 1 : n), text);
    return (int32_t)n;
}
static void fifa14_debug_prints(void) {
    /* BB_FIFA_APTTRACE=1: the UI scripts' trace() lines go to the log. The callback table is filled
     * when Apt starts, so the slot is swapped once it holds the game's own callback. */
    static int apt_checked, apt_on;
    if (!apt_checked) { const char *apt = getenv("BB_FIFA_APTTRACE"); apt_on = apt && *apt == '1'; apt_checked = 1; }
    if (apt_on) {
        void *volatile *slot = (void *volatile *)(uintptr_t)(0x800000000ull + 0x3ab4e10 + 0x48);
        if (*slot == (void *)(uintptr_t)(0x800000000ull + 0x77d960)) {
            *slot = (void *)fifa14_apt_trace;
            LOG("fifa14 UI (Apt) traces on");
        }
    }
    /* BB_FIFA_DEBUGPRINT=1: turn on fifa14's own debug prints (0x408d70 prints while the int at
     * 0x3554284 is set; they reach the log through the guest's stdout). */
    static int done;
    if (done) return;
    done = 1;
    const char *dbg = getenv("BB_FIFA_DEBUGPRINT");
    if (!dbg || *dbg != '1') return;
    *(volatile int32_t *)(uintptr_t)(0x800000000ull + 0x3554284) = 1;
    *(void *volatile *)(uintptr_t)(0x800000000ull + 0x3552400) = (void *)fifa14_debug_printf;
    LOG("fifa14 debug prints on");
}
static ABI int32_t netctl_info(int code, void *info) {
    fifa14_debug_prints();
    if (!info) return (int32_t)0x80412107;
    switch (code) {
    case 14: inet_ntop(AF_INET, &(uint32_t){local_address()}, info, 16); break;   /* IP_ADDRESS */
    case 15: snprintf(info, 16, "255.255.255.0"); break;                            /* NETMASK */
    case 16: case 17: inet_ntop(AF_INET, &server_addr, info, 16); break;            /* ROUTE, DNS */
    case 18: snprintf(info, 16, "0.0.0.0"); break;
    case 3: *(uint32_t *)info = 1500; break;                                         /* MTU */
    case 4: *(uint32_t *)info = 1; break;                                            /* LINK: up */
    case 11: *(uint32_t *)info = 0; break;                                           /* IP_CONFIG: DHCP */
    case 1: *(uint32_t *)info = 0; break;                                            /* DEVICE: wired */
    case 2: memset(info, 0, 6); ((uint8_t *)info)[0] = 0x02; ((uint8_t *)info)[5] = 0x33; break; /* ETHER_ADDR */
    default: memset(info, 0, 16); break;
    }
    LOG("netctl info %d", code);
    return 0;
}
static ABI int32_t netctl_nat(uint32_t *info) {
    if (!info) return (int32_t)0x80412107;
    /* {size, stun status, nat type, mapped address} */
    info[1] = 1; info[2] = 2; info[3] = local_address();
    return 0;
}
static ABI int32_t netctl_register(void *cb, void *arg, int32_t *cid) { (void)cb; (void)arg; if (cid) *cid = 1; return 0; }
static ABI int32_t netctl_ok(void) { return 0; }
static ABI int32_t netctl_result(int code, int *result) { (void)code; if (result) *result = 0; return 0; }

/* ---- PSN: signed in, PS Plus, an authorization code the server accepts ---- */
static const char *player_name(void) {
    const char *n = getenv("BB_USER_NAME");
    return n && *n ? n : "Player 1";
}
static uint64_t account_id(void) {
    uint64_t h = 1469598103934665603ull;
    for (const char *p = player_name(); *p; ++p) h = (h ^ (unsigned char)*p) * 1099511628211ull;
    return h & 0x7fffffffffffffffull;
}
static void online_id(char *out20) { /* {char data[16]; s8 term; s8 dummy[3]} */
    memset(out20, 0, 20);
    char clean[17]; int n = 0;
    for (const char *p = player_name(); *p && n < 16; ++p)
        clean[n++] = isalnum((unsigned char)*p) || *p == '-' || *p == '_' ? *p : '_';
    clean[n] = 0;
    memcpy(out20, clean, (size_t)n);
}
static int32_t next_request = 0x20000001;
/* Only the signed-in user (SceUserServiceUserId 1, runtime_services USER_ID) is on PSN: the other
 * user slots (-1, or local pads 2..4) are signed out, as on a PS4. fifa14's DirtySessionManager
 * walks 4 user slots ('soid'): with every slot "signed in" it sent one session join ('sjoi') per
 * slot, the 3 extra ones never completed, its pending count stayed > 0 and from then on it
 * ignored every invitation (no list refetch). */
#define NP_SIGNED_IN_USER 1
#define NP_ERROR_SIGNED_OUT ((int32_t)0x80550006)
static ABI int32_t np_state(int32_t user, uint32_t *state) { if (state) *state = user == NP_SIGNED_IN_USER ? 2 : 1; return 0; }
static ABI int32_t np_online_id(int32_t user, char *id) {
    if (!id) return (int32_t)0x80550003;
    if (user != NP_SIGNED_IN_USER) return NP_ERROR_SIGNED_OUT;
    online_id(id); return 0;
}
static ABI int32_t np_np_id(int32_t user, char *id) {
    if (!id) return (int32_t)0x80550003;
    if (user != NP_SIGNED_IN_USER) return NP_ERROR_SIGNED_OUT;
    memset(id, 0, 36); online_id(id); return 0;
}
static ABI int32_t np_account_id(int32_t user, uint64_t *id) {
    if (user != NP_SIGNED_IN_USER) return NP_ERROR_SIGNED_OUT;
    if (id) *id = account_id(); return 0;
}
static ABI int32_t np_country(int32_t user, char *code) { (void)user; if (code) { code[0] = 'u'; code[1] = 's'; code[2] = 0; code[3] = 0; } return 0; }
/* fifa14: SDK 1.x variants keyed by SceNpOnlineId instead of the user id. */
static ABI int32_t np_account_id_online(const void *online_id, uint64_t *id) { (void)online_id; if (id) *id = account_id(); return 0; }
static ABI int32_t np_country_online(const void *online_id, char *code) { (void)online_id; return np_country(1, code); }
static ABI int32_t np_language_online(const void *online_id, char *code) {
    (void)online_id; if (code) { code[0] = 'e'; code[1] = 'n'; code[2] = 0; } return 0;
}
static ABI int32_t np_request(const void *param) {
    (void)param;
    int32_t id = __atomic_fetch_add(&next_request, 1, __ATOMIC_RELAXED);
    if (net_log) LOG("PSN: request %#x created", id);
    return id;
}
static ABI int32_t np_ok(void) { return 0; }
static ABI int32_t np_user_by_account(uint64_t account, int32_t *user) {
    /* The only signed-in user is the local one (UserService id 1). */
    int mine = account == account_id();
    if (net_log) LOG("PSN: user for account %#llx -> %s", (unsigned long long)account, mine ? "1" : "not signed in here");
    if (!mine) return (int32_t)0x80550006;
    if (user) *user = 1;
    return 0;
}
static ABI int32_t np_poll(int32_t req, int32_t *result) { if (net_log > 1) LOG("PSN: poll %#x", req); if (result) *result = 0; return 0; }
static ABI int32_t np_wait(int32_t req, int32_t *result) { (void)req; if (result) *result = 0; return 0; }
static ABI int32_t np_check_plus(int32_t req, const void *param, uint8_t *result) {
    (void)req; (void)param;
    if (result) { memset(result, 0, 33); result[0] = 1; }
    LOG("PSN: PS Plus check -> authorized");
    return 0;
}
static ABI int32_t np_parental(int32_t req, int32_t user, int8_t *age, uint8_t *info) {
    (void)req; (void)user;
    if (age) *age = 30;
    if (info) memset(info, 0, 3);
    if (net_log) LOG("PSN: parental control -> unrestricted, age 30");
    return 0;
}
static ABI int32_t np_availability(int32_t req, int32_t user) { (void)req; (void)user; LOG("PSN: availability -> ok"); return 0; }
static size_t shared_read(const char *name, char *buf, size_t cap);
static void shared_write(const char *name, const void *data, size_t n);
static int presence_server(void);
static int bb_http(const char *method, const char *path, const void *body, size_t blen, char *out, size_t cap);
static ABI int32_t np_auth_code(int32_t req, const void *param, char *code, int32_t *issuer) {
    (void)req; (void)param;
    if (code) { memset(code, 0, 136); snprintf(code, 129, "UFC3NATIVE-%016llx", (unsigned long long)account_id()); }
    if (issuer) *issuer = 256;
    LOG("PSN: authorization code for %s", player_name());
    { /* signed in to the online server: the other copy lists this player as online */
        char me[20], name[48];
        online_id(me);
        snprintf(name, sizeof name, "online-%s.txt", me);
        if (presence_server()) {
            /* the online server's account for this player takes its PSN online id as its name
             * (it is what the others' friend lists, invitations and Blaze user lookups use) */
            char path[128], answer[32];
            snprintf(path, sizeof path, "/bb/hello?id=%s&psn=%016llx", me, (unsigned long long)account_id());
            int ok = bb_http("GET", path, NULL, 0, answer, sizeof answer);
            LOG("PSN: signed in to the online server as %s%s", me, ok >= 0 ? "" : " (no answer)");
        } else shared_write(name, "1", 1);
    }
    return 0;
}
/* The same answer, logged: which PSN web API the game wanted (sceNpWebApiCreateRequest:
 * user context, api group, path, method). */
static ABI int32_t np_webapi_context(int32_t lib, int32_t user) {
    /* A signed-out context stops the game before it says which profile or
     * session it wanted. A local id lets CreateRequest log the path. */
    if (net_log) LOG("PSN: web API context for library %d user %d -> 1", lib, user);
    return 1;
}
/* fifa14: the PSN calls around presence and notifications (push events: invitations, presence,
 * friends). Offline they answer "signed out" and the game refuses to sign in to EA servers.
 * Online: every request ends in HTTP 200; filters and push callbacks get ids and stay silent
 * (no event is ever delivered, like a PSN with nothing new). */
static int32_t next_push_id = 1;
static ABI int32_t np_webapi_status(int64_t req, int32_t *code) {
    if (!code) return (int32_t)0x80552904; /* NP_WEBAPI invalid argument */
    *code = 200;
    if (net_log) LOG("PSN: web API request %lld -> HTTP 200", (long long)req);
    return 0;
}
static ABI int32_t np_webapi_push_filter(int32_t ctx, const void *types, uint64_t count) {
    (void)types;
    int32_t id = __atomic_fetch_add(&next_push_id, 1, __ATOMIC_RELAXED);
    LOG("PSN: push event filter %d (library %d, %llu data types)", id, ctx, (unsigned long long)count);
    return id;
}
/* Service push filters and their callbacks, kept so an event can be delivered: fifa14's
 * DirtySessionManager learns of a new invitation by its "sessionInvitation" service push event
 * (then it fetches its invitation list again). */
static void peer_online_id(char *out, size_t cap);
typedef void (ABI *ServicePushCallback)(int32_t user_ctx, int32_t callback_id, const char *service,
                                        uint32_t label, const void *to, const void *from,
                                        const void *data_type, const char *data, size_t data_len, void *arg);
static struct { int32_t id; char service[32]; } push_filters[16];
static struct { int32_t id, user_ctx, filter; void *cb, *arg; } push_callbacks[16];
static ABI int32_t np_webapi_service_filter(int32_t ctx, int32_t handle, const char *service, uint32_t label,
                                            const void *types, uint64_t count) {
    (void)handle; (void)label; (void)types;
    int32_t id = __atomic_fetch_add(&next_push_id, 1, __ATOMIC_RELAXED);
    for (int i = 0; i < 16; ++i) if (!push_filters[i].id) {
        push_filters[i].id = id;
        snprintf(push_filters[i].service, sizeof push_filters[i].service, "%s", service ? service : "");
        break;
    }
    LOG("PSN: service push event filter %d (library %d, service %s, %llu data types)", id, ctx,
        service ? service : "-", (unsigned long long)count);
    return id;
}
static ABI int32_t np_webapi_push_callback(int32_t user_ctx, int32_t filter, void *cb, void *arg) {
    int32_t id = __atomic_fetch_add(&next_push_id, 1, __ATOMIC_RELAXED);
    for (int i = 0; i < 16; ++i) if (!push_callbacks[i].id) {
        push_callbacks[i].id = id; push_callbacks[i].user_ctx = user_ctx; push_callbacks[i].filter = filter;
        push_callbacks[i].cb = cb; push_callbacks[i].arg = arg;
        break;
    }
    if (net_log) LOG("PSN: push event callback %d (context %d, filter %d, function %p)", id, user_ctx, filter, cb);
    return id;
}
/* Deliver a service push event to the callbacks of the filters for `service` (on the calling guest
 * thread). `to` is this player. */
static int push_service_event(const char *service, const char *np_service, const char *data_type) {
    int sent = 0;
    struct { char online_id[20]; uint8_t reserved[44]; } to, from;
    struct { char val[64]; } type;
    memset(&to, 0, sizeof to); memset(&from, 0, sizeof from); memset(&type, 0, sizeof type);
    online_id(to.online_id);
    char peer[20];
    peer_online_id(peer, sizeof peer);
    snprintf(from.online_id, 17, "%s", peer);
    snprintf(type.val, sizeof type.val, "%s", data_type);
    for (int i = 0; i < 16; ++i) {
        if (!push_callbacks[i].id || !push_callbacks[i].cb) continue;
        int match = 0;
        for (int f = 0; f < 16; ++f)
            if (push_filters[f].id && push_filters[f].id == push_callbacks[i].filter && strstr(push_filters[f].service, service))
                match = 1;
        if (!match) continue;
        LOG("PSN: push event %s -> callback %d (function %p)", data_type, push_callbacks[i].id, push_callbacks[i].cb);
        ((ServicePushCallback)push_callbacks[i].cb)(push_callbacks[i].user_ctx, push_callbacks[i].id, np_service, 0,
                                                    &to, &from, &type, "{}", 2, push_callbacks[i].arg);
        ++sent;
    }
    return sent;
}
static ABI int32_t np_webapi_ok(void) { return 0; }

typedef struct {
    int used;
    int64_t id;
    char body[16384]; /* the friend list names every player of the online server */
    size_t len, read_at;
    int presence; /* PUT .../presence/gameStatus: the body sent is this player's game status */
    int session;  /* 2: POST /v1/sessions (body = the new session), 3: POST .../invitations */
    char sid[64];
} WebReq;
static WebReq web_reqs[8];

static const char *peer_name(void) {
    const char *n = getenv("BB_PEER_NAME");
    return n && *n ? n : "Rival";
}
/* The friend's PSN identity, as its own copy computes it (account_id/online_id of its BB_USER_NAME). */
static uint64_t peer_account_id(void) {
    uint64_t h = 1469598103934665603ull;
    for (const char *p = peer_name(); *p; ++p) h = (h ^ (unsigned char)*p) * 1099511628211ull;
    return h & 0x7fffffffffffffffull;
}
static void peer_online_id(char *out, size_t cap) {
    size_t n = 0;
    for (const char *p = peer_name(); *p && n < 16 && n + 1 < cap; ++p)
        out[n++] = isalnum((unsigned char)*p) || *p == '-' || *p == '_' ? *p : '_';
    out[n] = 0;
}
/* PSN web API "npId": base64 of "<onlineId>@<region>.<env>" (what sceNpWebApiUtilityParseNpId reads). */
static const char b64_chars[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
static void b64_encode(const char *in, char *out, size_t cap) {
    size_t len = strlen(in), n = 0;
    for (size_t i = 0; i < len && n + 5 < cap; i += 3) {
        uint32_t v = (uint32_t)(unsigned char)in[i] << 16;
        if (i + 1 < len) v |= (uint32_t)(unsigned char)in[i + 1] << 8;
        if (i + 2 < len) v |= (unsigned char)in[i + 2];
        out[n++] = b64_chars[(v >> 18) & 63];
        out[n++] = b64_chars[(v >> 12) & 63];
        out[n++] = i + 1 < len ? b64_chars[(v >> 6) & 63] : '=';
        out[n++] = i + 2 < len ? b64_chars[v & 63] : '=';
    }
    out[n] = 0;
}
static size_t b64_decode(const char *in, char *out, size_t cap) {
    uint32_t v = 0; int bits = 0; size_t n = 0;
    for (; *in && *in != '"' && n + 1 < cap; ++in) {
        const char *c = strchr(b64_chars, *in);
        if (*in == '=' || !c) { if (*in == '=') break; return 0; }
        v = (v << 6) | (uint32_t)(c - b64_chars); bits += 6;
        if (bits >= 8) { bits -= 8; out[n++] = (char)((v >> bits) & 0xff); }
    }
    out[n] = 0;
    return n;
}
/* sceNpWebApiUtilityParseNpId(const char *jsonNpId, SceNpId *npId): SceNpId = {SceNpOnlineId handle
 * (char data[16], term, dummy[3]); u8 opt[8]; u8 reserved[8]}. */
static ABI int32_t np_webapi_parse_npid(const char *json, uint8_t *npid) {
    if (!json || !npid) return (int32_t)0x80552904;
    char text[64];
    size_t n = b64_decode(json, text, sizeof text);
    if (!n) { snprintf(text, sizeof text, "%.40s", json); }  /* not base64: take it as the online id */
    char *at = strchr(text, '@');
    if (at) *at = 0;
    memset(npid, 0, 36);
    size_t k = 0;
    for (const char *c = text; *c && *c != '"' && k < 16; ++c) npid[k++] = (uint8_t)*c;
    if (at) { const char *r = at + 1; for (int i = 0; i < 8 && r[i] && r[i] != '"'; ++i) npid[20 + i] = (uint8_t)r[i]; }
    if (net_log) LOG("PSN: parse npId %.48s -> %.16s", json, (const char *)npid);
    return 0;
}
/* PSN presence between game copies: what one copy PUTs as its gameStatus ("<onlineId>.txt" in
 * BB_PRESENCE_DIR or on the online server) is what the others' friend lists show for it. */
static size_t shared_read(const char *name, char *buf, size_t cap);
static void shared_write(const char *name, const void *data, size_t n);
static int presence_server(void);
static int bb_http(const char *method, const char *path, const void *body, size_t blen, char *out, size_t cap);
static void json_escape(const char *in, size_t len, char *out, size_t cap) {
    size_t n = 0;
    for (size_t i = 0; i < len && in[i] && n + 7 < cap; ++i) {
        unsigned char c = (unsigned char)in[i];
        if (c == '"' || c == '\\') { out[n++] = '\\'; out[n++] = (char)c; }
        else if (c < 0x20) n += (size_t)snprintf(out + n, cap - n, "\\u%04x", c);
        else out[n++] = (char)c;
    }
    out[n] = 0;
}
/* The status text out of the PUT body ({"gameStatus":"..."}), kept JSON-escaped. */
static void presence_store(const char *data, size_t size) {
    char me[20], name[48];
    online_id(me);
    snprintf(name, sizeof name, "%s.txt", me);
    if (!data) return;
    char body[512];
    size_t n = size < sizeof body - 1 ? size : sizeof body - 1;
    memcpy(body, data, n); body[n] = 0;
    const char *v = strstr(body, "\"gameStatus\"");
    char value[400] = "";
    if (v && (v = strchr(v + 12, '"'))) {
        const char *start = ++v; size_t k = 0;
        while (v[k] && !(v[k] == '"' && (k == 0 || v[k - 1] != '\\'))) ++k;
        snprintf(value, sizeof value, "%.*s", (int)k, start);   /* already escaped in the body */
    } else json_escape(body, n, value, sizeof value);
    shared_write(name, value, strlen(value));
    if (net_log) LOG("PSN: presence gameStatus of %s = %.200s", me, value);
}
static void presence_load(const char *who, char *out, size_t cap) {
    char name[48];
    snprintf(name, sizeof name, "%s.txt", who);
    out[0] = 0;
    shared_read(name, out, cap);
}
/* fifa14 Amistosos Online lists the PSN friends that are online. BB_PEER_NAME set (two copies on one
 * PC, or a friend's PC): that player is the one friend, online and playing this game. */
/* The PSN friends: with the online server, every other player it knows (GET /bb/friends: online
 * while its game is connected); otherwise the one friend BB_PEER_NAME (two copies on one PC). */
#define MAX_FRIENDS 24
static struct { char id[20]; uint64_t account; int online; char status[320]; } friends[MAX_FRIENDS];
static int friend_count;
static pthread_mutex_t friends_lock = PTHREAD_MUTEX_INITIALIZER;
static void load_friends(void) {
    char me[20];
    online_id(me);
    pthread_mutex_lock(&friends_lock);
    friend_count = 0;
    if (presence_server()) {
        static __thread char list[16384];
        char path[96];
        snprintf(path, sizeof path, "/bb/friends?id=%s", me);
        if (bb_http("GET", path, NULL, 0, list, sizeof list) > 0) {
            for (char *line = list; line && *line && friend_count < MAX_FRIENDS;) {
                char *next = strchr(line, '\n');
                if (next) *next++ = 0;
                char *f[4] = {line, NULL, NULL, NULL};
                for (int i = 1; i < 4 && f[i - 1]; ++i) {
                    char *tab = strchr(f[i - 1], '\t');
                    if (tab) { *tab = 0; f[i] = tab + 1; }
                }
                if (f[1] && f[2] && f[0][0]) {
                    snprintf(friends[friend_count].id, sizeof friends[0].id, "%.16s", f[0]);
                    friends[friend_count].account = strtoull(f[1], NULL, 10);
                    friends[friend_count].online = f[2][0] == '1';
                    snprintf(friends[friend_count].status, sizeof friends[0].status, "%s", f[3] ? f[3] : "");
                    ++friend_count;
                }
                line = next;
            }
        } else LOG("PSN: friend list: the online server did not answer");
    } else {
        const char *set = getenv("BB_PEER_NAME");
        if (set && *set) {
            char flag[8], flag_name[48];
            peer_online_id(friends[0].id, sizeof friends[0].id);
            friends[0].account = peer_account_id();
            presence_load(friends[0].id, friends[0].status, sizeof friends[0].status);
            /* online only once the friend's copy signed in to the online server (online-<id>.txt,
             * written with its login's PSN authorization code, removed when that copy starts) */
            snprintf(flag_name, sizeof flag_name, "online-%s.txt", friends[0].id);
            friends[0].online = shared_read(flag_name, flag, sizeof flag) > 0;
            friend_count = 1;
        }
    }
    pthread_mutex_unlock(&friends_lock);
}
static void friend_list_json(char *out, size_t cap) {
    load_friends();
    size_t n = (size_t)snprintf(out, cap, "{\"friendList\":[");
    pthread_mutex_lock(&friends_lock);
    int listed = 0;
    for (int i = 0; i < friend_count && n + 700 < cap; ++i) {
        char raw[40], npid[64];
        snprintf(raw, sizeof raw, "%s@b7.us", friends[i].id);
        b64_encode(raw, npid, sizeof npid);
        const char *on = friends[i].online ? "online" : "offline";
        n += (size_t)snprintf(out + n, cap - n,
            "%s{\"onlineId\":\"%s\",\"npId\":\"%s\",\"accountId\":\"%llu\",\"relation\":\"friend\","
            "\"personalDetail\":{\"displayName\":\"%s\"},\"avatarUrl\":\"\","
            /* fifa14 (0x1d4a650) reads presence.onlineStatus, then presence.platformInfoList[] for
             * platform "PS4" (onlineStatus, gameStatus); a presence.primaryInfo makes it drop the
             * presence (the friend shows offline). */
            "\"presence\":{\"onlineStatus\":\"%s\","
            "\"platformInfoList\":[{\"platform\":\"PS4\",\"onlineStatus\":\"%s\",\"gameStatus\":\"%s\","
            "\"gameTitleInfo\":{\"npTitleId\":\"CUSA00111_00\",\"titleName\":\"FIFA 14\"}}]}}",
            listed ? "," : "", friends[i].id, npid, (unsigned long long)friends[i].account, friends[i].id,
            on, on, friends[i].online ? friends[i].status : "");
        ++listed;
    }
    pthread_mutex_unlock(&friends_lock);
    snprintf(out + n, cap - n, "],\"start\":0,\"size\":%d,\"totalResults\":%d}", listed, listed);
}
/* A friend's online id by PSN account id ("" when unknown). */
static void friend_by_account(uint64_t account, char *out, size_t cap) {
    out[0] = 0;
    pthread_mutex_lock(&friends_lock);
    for (int i = 0; i < friend_count; ++i)
        if (friends[i].account == account) { snprintf(out, cap, "%s", friends[i].id); break; }
    pthread_mutex_unlock(&friends_lock);
}
static void profile_json(char *out, size_t cap, const char *ids) {
    /* One object per account id. The local id uses this PC's player name. */
    size_t n = 0;
    n += (size_t)snprintf(out + n, cap - n, "{\"profiles\":[");
    int first = 1;
    const char *p = ids;
    while (*p && n + 160 < cap) {
        char tok[32]; int k = 0;
        while (*p && *p != ',' && *p != '&' && k < 31) tok[k++] = *p++;
        tok[k] = 0;
        if (*p == ',') ++p;
        if (!k) break;
        unsigned long long id = strtoull(tok, NULL, 10);
        char peer_id[20];
        friend_by_account(id, peer_id, sizeof peer_id);
        if (!peer_id[0]) peer_online_id(peer_id, sizeof peer_id);
        const char *name = id == account_id() ? player_name() : peer_id;
        n += (size_t)snprintf(out + n, cap - n,
            "%s{\"accountId\":\"%s\",\"onlineId\":\"%s\",\"personalDetail\":{\"displayName\":\"%s\"}}",
            first ? "" : ",", tok, name, name);
        first = 0;
        if (*p == '&' || *p == '?') break;
    }
    snprintf(out + n, cap - n, "]}");
}

/* ---- PSN sessions and invitations between game copies (BB_PRESENCE_DIR) ----
 * fifa14 invites a friend with a PSN session: POST /v1/sessions (multipart: session JSON + the
 * game's session data, which names its Blaze game), then POST /v1/sessions/<id>/invitations
 * {"to":[onlineId]}. The friend's console tells its game with a SystemService SessionInvitation
 * event (+0x04 sessionId, +0x34 invitationId, +0x74 = 1: read by the game's listener at
 * 0x1d34f00); the game then reads the session and joins. Here the session files sit in the
 * shared folder and the invited copy gets the event. */
static int shared_path(char *out, size_t cap, const char *name) {
    const char *dir = getenv("BB_PRESENCE_DIR");
    if (!dir || !*dir) { out[0] = 0; return 0; }
    snprintf(out, cap, "%s/%s", dir, name);
    return 1;
}
/* Without BB_PRESENCE_DIR the same values live on the online server (tools/fifa14_presence.py,
 * HTTP on its port 40080): what works between two copies on one PC works between PCs. */
static int presence_server(void) {
    const char *dir = getenv("BB_PRESENCE_DIR");
    configure();
    return online && server_addr && !(dir && *dir);
}
/* One HTTP/1.0 request to the online server; the answer's body (up to cap - 1 bytes, NUL ended) in
 * `out`. Returns the body length for a 2xx answer, -1 otherwise. Blocking, 3 s timeouts: called on
 * the game's PSN request threads and the invitation poller, never per frame. */
static int bb_http(const char *method, const char *path, const void *body, size_t blen, char *out, size_t cap) {
    if (out && cap) out[0] = 0;
    HostSocket s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == BAD_SOCKET) return -1;
#ifdef _WIN32
    DWORD tmo = 3000;
#else
    struct timeval tmo = {3, 0};
#endif
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char *)&tmo, sizeof tmo);
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, (const char *)&tmo, sizeof tmo);
    struct sockaddr_in to = {.sin_family = AF_INET, .sin_port = htons(40080)};
    to.sin_addr.s_addr = server_addr;
    if (connect(s, (struct sockaddr *)&to, sizeof to) != 0) { close_socket(s); return -1; }
    char head[512];
    int hn = snprintf(head, sizeof head, "%s %s HTTP/1.0\r\nHost: %s\r\nContent-Length: %zu\r\nConnection: close\r\n\r\n",
                      method, path, server_host, blen);
    int ok = send(s, head, hn, 0) == hn;
    for (size_t sent = 0; ok && sent < blen;) {
        int k = send(s, (const char *)body + sent, (int)(blen - sent), 0);
        if (k <= 0) ok = 0; else sent += (size_t)k;
    }
    static __thread char reply[70000];
    size_t got = 0;
    while (ok && got < sizeof reply - 1) {
        int k = recv(s, reply + got, (int)(sizeof reply - 1 - got), 0);
        if (k <= 0) break;
        got += (size_t)k;
    }
    close_socket(s);
    reply[got] = 0;
    int status = 0;
    if (!ok || sscanf(reply, "HTTP/%*s %d", &status) != 1 || status < 200 || status > 299) return -1;
    const char *b = strstr(reply, "\r\n\r\n");
    if (!b) return -1;
    b += 4;
    size_t n = got - (size_t)(b - reply);
    if (out && cap) { if (n > cap - 1) n = cap - 1; memcpy(out, b, n); out[n] = 0; }
    return (int)n;
}
/* This player's pending invitation ("invite-<onlineId>.txt") is polled by a background thread (the
 * game asks for it every frame); every other value is read when the game needs it. */
static pthread_mutex_t invite_lock = PTHREAD_MUTEX_INITIALIZER;
static char invite_key[64], invite_value[512];
static size_t invite_len;
static void online_id(char *out20);
static void *invite_poller(void *arg) {
    (void)arg;
    char path[128], value[512];
    snprintf(path, sizeof path, "/bb/kv/%s", invite_key);
    for (;;) {
        int n = bb_http("GET", path, NULL, 0, value, sizeof value);
        pthread_mutex_lock(&invite_lock);
        if (n >= 0) { memcpy(invite_value, value, (size_t)n + 1); invite_len = (size_t)n; }
        else { invite_value[0] = 0; invite_len = 0; } /* 404: none (or the server is away) */
        pthread_mutex_unlock(&invite_lock);
#ifdef _WIN32
        Sleep(1000);
#else
        sleep(1);
#endif
    }
    return NULL;
}
static int invite_key_of(const char *name) {
    char me[20], mine[64];
    online_id(me);
    snprintf(mine, sizeof mine, "invite-%s.txt", me);
    if (strcmp(name, mine)) return 0;
    if (!invite_key[0]) snprintf(invite_key, sizeof invite_key, "%s", mine);
    static int started;
    if (!__atomic_exchange_n(&started, 1, __ATOMIC_ACQ_REL)) {
        pthread_t t;
        if (pthread_create(&t, NULL, invite_poller, NULL) == 0) pthread_detach(t);
    }
    return 1;
}
static size_t shared_read(const char *name, char *buf, size_t cap) {
    char path[512];
    if (!cap) return 0;
    buf[0] = 0;
    if (presence_server()) {
        if (invite_key_of(name)) {
            pthread_mutex_lock(&invite_lock);
            size_t n = invite_len < cap - 1 ? invite_len : cap - 1;
            memcpy(buf, invite_value, n); buf[n] = 0;
            pthread_mutex_unlock(&invite_lock);
            return n;
        }
        snprintf(path, sizeof path, "/bb/kv/%s", name);
        int n = bb_http("GET", path, NULL, 0, buf, cap);
        return n > 0 ? (size_t)n : 0;
    }
    if (!shared_path(path, sizeof path, name)) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    size_t n = fread(buf, 1, cap - 1, f);
    buf[n] = 0;
    fclose(f);
    return n;
}
static void shared_write(const char *name, const void *data, size_t n) {
    char path[512];
    if (presence_server()) {
        snprintf(path, sizeof path, "/bb/kv/%s", name);
        if (bb_http("PUT", path, data, n, NULL, 0) < 0) LOG("PSN: could not store %s on the online server", name);
        if (invite_key_of(name)) { /* our own invitation slot: the poller's copy follows at once */
            pthread_mutex_lock(&invite_lock);
            size_t k = n < sizeof invite_value - 1 ? n : sizeof invite_value - 1;
            memcpy(invite_value, data, k); invite_value[k] = 0; invite_len = k;
            pthread_mutex_unlock(&invite_lock);
        }
        return;
    }
    if (!shared_path(path, sizeof path, name)) return;
    FILE *f = fopen(path, "wb");
    if (f) { fwrite(data, 1, n, f); fclose(f); }
}
static void path_sid(const char *path, char *out, size_t cap) {
    const char *p = strstr(path, "/sessions/");
    size_t n = 0;
    if (p) for (p += 10; *p && *p != '/' && *p != '?' && n + 1 < cap; ++p)
        out[n++] = isalnum((unsigned char)*p) || *p == '-' ? *p : '_';
    out[n] = 0;
}
static const char *memfind(const char *hay, size_t n, const char *needle) {
    size_t k = strlen(needle);
    for (size_t i = 0; k && i + k <= n; ++i) if (!memcmp(hay + i, needle, k)) return hay + i;
    return NULL;
}
/* The binary part of the multipart body the session was created with (its session data). */
static size_t session_data(const char *sid, char *out, size_t cap) {
    char name[128];
    snprintf(name, sizeof name, "session-%s.data", sid);
    return shared_read(name, out, cap);
}
/* The session-data part of the multipart body a session is created with (fifa14: 8 bytes, its
 * Blaze game id), after the session JSON and a ~125 KB session-image. */
static void session_store_data(const char *sid, const char *data, size_t size) {
    const char *at = memfind(data, size, "Content-Description:session-data");
    const char *start = at ? memfind(at, size - (size_t)(at - data), "\r\n\r\n") : NULL;
    if (!start) { LOG("PSN: session %s has no session-data part", sid); return; }
    start += 4;
    const char *end = memfind(start, size - (size_t)(start - data), "\r\n--");
    size_t k = end ? (size_t)(end - start) : size - (size_t)(start - data);
    char name[128];
    snprintf(name, sizeof name, "session-%s.data", sid);
    shared_write(name, start, k);
    LOG("PSN: session %s data: %zu bytes (first u32 %u)", sid, k, k >= 4 ? *(const uint32_t *)start : 0);
}
static void log_body(const char *what, const char *data, size_t n) {
    char text[700]; size_t k = 0;
    for (size_t i = 0; i < n && k + 4 < sizeof text; ++i) {
        unsigned char c = (unsigned char)data[i];
        if (c >= 0x20 && c < 0x7f) text[k++] = (char)c;
        else if (c == '\n') { text[k++] = '|'; }
        else if (c != '\r') text[k++] = '.';
    }
    text[k] = 0;
    LOG("PSN: %s (%zu bytes): %s", what, n, text);
}
static char last_session[64]; /* the PSN session this copy created last (its game's invites) */
static int invite_listed;     /* this player's invitation list was served with the pending invitation */
/* sceInvitationDialogOpen (runtime_services): the PS4 invite dialog, where the player picks friends
 * and the system sends the invitation, to this copy's last session. The friend: one whose online id
 * the game put in the dialog's param (the friend picked in Amistosos Online), else BB_PEER_NAME,
 * else the only (or first) friend online. Returns 1 with the invited friend's online id in
 * `invited` (the dialog result lists it), 0 when nobody was invited. */
int runtime_net_invite_peer(const void *param, char *invited, size_t cap) {
    const char *peer = getenv("BB_PEER_NAME");
    char me[20], who[20] = "", name[64], line[256];
    if (invited && cap) invited[0] = 0;
    if (!last_session[0]) {
        LOG("PSN: invitation dialog: no session to invite to");
        return 0;
    }
    online_id(me);
    load_friends();
    if (param) {
        const unsigned char *p = param;
        char hex[3 * 64 + 1];
        for (int row = 0; row < 0x100; row += 64) {
            for (int i = 0; i < 64; ++i) snprintf(hex + 3 * i, 4, "%02x ", p[row + i]);
            LOG("PSN: invitation dialog param +%#x: %s", row, hex);
        }
        /* SceInvitationDialogParam: base param, size 0x90, mode, user id, then pointers to its
         * data (+0x40, +0x48): the chosen friend's online id sits behind one of them. Search the
         * param and what its pointers (two levels) point to, where readable. */
        const unsigned char *blocks[1 + 18 + 18 * 64];
        int nb = 0;
        blocks[nb++] = p;
        for (int level = 0, from = 0; level < 2; ++level) {
            int to = nb;
            for (int b = from; b < to; ++b)
                for (int q = 0; q < (b == 0 ? 0x90 : 0x200) / 8 && nb < (int)(sizeof blocks / sizeof *blocks); ++q) {
                    uint64_t v; memcpy(&v, blocks[b] + q * 8, 8);
                    if (v < 0x10000 || (v & 7)) continue;
#ifdef _WIN32
                    MEMORY_BASIC_INFORMATION mi;
                    if (!VirtualQuery((void *)(uintptr_t)v, &mi, sizeof mi) || mi.State != MEM_COMMIT ||
                        (mi.Protect & (PAGE_NOACCESS | PAGE_GUARD)) ||
                        (uintptr_t)mi.BaseAddress + mi.RegionSize < v + 0x200) continue;
#else
                    continue;
#endif
                    blocks[nb++] = (const unsigned char *)(uintptr_t)v;
                }
            from = to;
        }
        pthread_mutex_lock(&friends_lock);
        for (int b = 0; b < nb && !who[0]; ++b)
            for (int i = 0; i < friend_count && !who[0]; ++i) {
                size_t k = strlen(friends[i].id);
                for (size_t at = 0; k && at + k < (b == 0 ? 0x100u : 0x200u); ++at)
                    if (!memcmp(blocks[b] + at, friends[i].id, k) && blocks[b][at + k] == 0) {
                        snprintf(who, sizeof who, "%s", friends[i].id);
                        break;
                    }
            }
        pthread_mutex_unlock(&friends_lock);
        if (who[0]) LOG("PSN: invitation dialog: the game chose %s", who);
        else LOG("PSN: invitation dialog: no friend's online id found in its param (%d blocks)", nb);
    }
    if (!who[0] && peer && *peer) peer_online_id(who, sizeof who);
    if (!who[0]) {
        pthread_mutex_lock(&friends_lock);
        for (int i = 0; i < friend_count && !who[0]; ++i)
            if (friends[i].online) snprintf(who, sizeof who, "%s", friends[i].id);
        pthread_mutex_unlock(&friends_lock);
    }
    if (!who[0]) {
        LOG("PSN: invitation dialog: no friend to invite");
        return 0;
    }
    int n = snprintf(line, sizeof line, "%s\n%s-inv\n%s\n", last_session, last_session, me);
    snprintf(name, sizeof name, "invite-%s.txt", who);
    shared_write(name, line, (size_t)n);
    LOG("PSN: invitation dialog: %s invited to session %s", who, last_session);
    if (invited && cap) snprintf(invited, cap, "%s", who);
    return 1;
}
static void session_send(WebReq *r, const char *data, size_t size) {
    char me[20], name[128];
    online_id(me);
    if (r->session == 2) {
        session_store_data(r->sid, data, size);
        snprintf(name, sizeof name, "session-%s.host", r->sid);
        shared_write(name, me, strlen(me));
        snprintf(last_session, sizeof last_session, "%s", r->sid);
        log_body("session created", data, size > 600 ? 600 : size);
    } else if (r->session == 3) {
        log_body("invitation sent", data, size);
        const char *end = data + size;
        const char *to = memfind(data, size, "\"to\"");
        const char *p = to ? memchr(to, '[', (size_t)(end - to)) : NULL;
        while (p && p < end && *p != ']') {
            const char *q = memchr(p, '"', (size_t)(end - p));
            if (!q) break;
            const char *e = memchr(q + 1, '"', (size_t)(end - q - 1));
            if (!e) break;
            char who[24];
            size_t k = (size_t)(e - q - 1) < sizeof who - 1 ? (size_t)(e - q - 1) : sizeof who - 1;
            memcpy(who, q + 1, k); who[k] = 0;
            char line[256];
            int n = snprintf(line, sizeof line, "%s\n%s-inv\n%s\n", r->sid, r->sid, me);
            snprintf(name, sizeof name, "invite-%s.txt", who);
            shared_write(name, line, (size_t)n);
            LOG("PSN: invitation to %s for session %s", who, r->sid);
            p = e + 1;
        }
    }
}
/* The answer to a sessionInvitation request, decided when it is created. */
static void session_answer(WebReq *slot, const char *path, int32_t method) {
    char me[20], sid[64], host[24] = "", line[256], name[128];
    online_id(me);
    path_sid(path, sid, sizeof sid);
    if (method == 1 && !strcmp(path, "/v1/sessions")) {
        static int count;
        snprintf(slot->sid, sizeof slot->sid, "%08X-0000-4000-8000-%012llX",
                 (unsigned)(account_id() & 0xffffffffu), (unsigned long long)time(NULL) * 16 + (unsigned)(++count & 15));
        slot->session = 2;
        snprintf(slot->body, sizeof slot->body, "{\"sessionId\":\"%s\"}", slot->sid);
    } else if (method == 1 && strstr(path, "/invitations")) {
        snprintf(slot->sid, sizeof slot->sid, "%s", sid);
        slot->session = 3;
        snprintf(slot->body, sizeof slot->body, "{\"invitationId\":\"%s-inv\"}", sid);
    } else if (method == 0 && strstr(path, "/v1/users/") && strstr(path, "/invitations")) {
        snprintf(name, sizeof name, "invite-%s.txt", me);
        if (shared_read(name, line, sizeof line)) {
            char s1[64] = "", from[24] = "";
            sscanf(line, "%63[^\n]\n%*[^\n]\n%23[^\n]", s1, from);
            snprintf(slot->body, sizeof slot->body,
                "{\"invitations\":[{\"invitationId\":\"%s-inv\",\"sessionId\":\"%s\",\"expired\":false,"
                "\"usedFlag\":false,\"receivedDate\":\"2014-01-01T00:00:00Z\",\"fromUser\":{\"onlineId\":\"%s\",\"platform\":\"PS4\"}}],"
                "\"start\":0,\"size\":1,\"totalResults\":1}", s1, s1, from);
            invite_listed = 1;
            LOG("PSN: invitation list of %s served with session %s", me, s1);
        } else snprintf(slot->body, sizeof slot->body, "{\"invitations\":[],\"start\":0,\"size\":0,\"totalResults\":0}");
    } else if (method == 0 && sid[0] && strstr(path, "/sessionData")) {
        slot->len = session_data(sid, slot->body, sizeof slot->body);
        LOG("PSN: session %s data -> %zu bytes", sid, slot->len);
        return;
    } else if (method == 0 && sid[0]) {
        snprintf(name, sizeof name, "session-%s.host", sid);
        shared_read(name, host, sizeof host);
        /* DirtySessionManager (fifa14) reads sessionId, sessionPrivacy, sessionMaxUser, sessionName,
         * sessionStatus and joinableFlag; without joinableFlag it keeps asking again. */
        snprintf(slot->body, sizeof slot->body,
            "{\"sessionId\":\"%s\",\"sessionType\":\"owner-migration\",\"sessionPrivacy\":\"public\",\"sessionMaxUser\":2,"
            "\"sessionName\":\"%s\",\"sessionStatus\":\"\",\"joinableFlag\":true,\"sessionLockFlag\":false,"
            "\"sessionCreateTimestamp\":\"2014-01-01T00:00:00Z\",\"availablePlatforms\":[\"PS4\"],"
            "\"sessionCreator\":{\"onlineId\":\"%s\",\"platform\":\"PS4\"},\"members\":[{\"onlineId\":\"%s\",\"platform\":\"PS4\"}]}",
            sid, host, host, host);
    } else snprintf(slot->body, sizeof slot->body, "{}");
    slot->len = strlen(slot->body);
}
/* sceSystemServiceReceiveEvent (online): an invitation another copy wrote for this player is
 * delivered once, as if accepted from the PS4 notification. */
static char delivered_invite[256];
/* An invitation for this player not delivered yet (its file's text in `line`). */
static int invite_pending(char *line, size_t cap) {
    char me[20], name[64];
    online_id(me);
    snprintf(name, sizeof name, "invite-%s.txt", me);
    return shared_read(name, line, cap) && strcmp(line, delivered_invite);
}
/* sceSystemServiceGetStatus (online): the game reads its events only while eventNum > 0.
 * A new invitation goes in two steps, as on a PS4: first the "sessionInvitation" push event (the
 * game's DirtySessionManager marks its invitation list stale and fetches it again, now with the
 * invitation), then, once that list was served, the SessionInvitation system event (the player
 * accepted it): the game finds its invitation id in the list and joins the session. */
static char pushed_invite[256];
static time_t invite_first_push, invite_event_at;
static ABI int32_t net_system_status(unsigned char *status) {
    char line[256];
    fifa14_debug_prints(); /* polled every frame: swaps the Apt trace callback once Apt has started */
    if (!status) return (int32_t)0x80A10003;
    memset(status, 0, 12);
    static time_t pushed_at;
    if (!invite_pending(line, sizeof line)) return 0;
    time_t now = time(NULL);
    if (strcmp(line, pushed_invite)) {
        snprintf(pushed_invite, sizeof pushed_invite, "%s", line);
        pushed_at = invite_first_push = now;
        invite_event_at = 0;
        invite_listed = 0;
        if (!push_service_event("sessionInvitation", "np:service:invitation", "np:service:invitation"))
            invite_listed = 1; /* nobody listens for the push: deliver the event directly */
        return 0;
    }
    /* A push the game ignores (its session module busy, e.g. inviting someone itself) is sent
     * again after 5 s until the invitation list is fetched. */
    if (!invite_listed && now - pushed_at >= 5) {
        pushed_at = now;
        push_service_event("sessionInvitation", "np:service:invitation", "np:service:invitation");
    }
    /* The game itself refetches a stale invitation list only while handling the SessionInvitation
     * event (0xb7da10: 'giud' == 0 -> control 'ginv'); after its first invitation the push alone no
     * longer makes it fetch. So the event also goes out when the list was not fetched 3 s after
     * the push (that delivery only gets the list fetched), and again once it was (the join). */
    if ((invite_listed || now - invite_first_push >= 3) && now - invite_event_at >= 2)
        *(int32_t *)status = 1;
    return 0;
}
static ABI int32_t net_system_event(uint8_t *event) {
    char line[256];
    if (!event) return (int32_t)0x80A10003;
    if (!invite_pending(line, sizeof line)) return (int32_t)0x80A10004;
    invite_event_at = time(NULL);
    /* delivered for good only once the game holds the invitation in its list (see above) */
    if (invite_listed) snprintf(delivered_invite, sizeof delivered_invite, "%s", line);
    char sid[64] = "", inv[80] = "", from[24] = "";
    sscanf(line, "%63[^\n]\n%79[^\n]\n%23[^\n]", sid, inv, from);
    memset(event, 0, 0x2004);
    *(uint32_t *)event = 0x10000002;                /* SessionInvitation */
    snprintf((char *)event + 0x04, 0x30, "%s", sid);
    /* With an invitation id (+0x74 = 1) the game (0xb7da10) finds it in its invitation list
     * ('ginv'/'giii', fetched again after the push event), clears it ('cssi') and joins. Without
     * one it only keeps re-reading the session. */
    snprintf((char *)event + 0x34, 0x40, "%s", inv);
    *(uint32_t *)(event + 0x74) = 1;
    snprintf((char *)event + 0x78, 17, "%s", from); /* the inviting player's online id */
    LOG("SystemService: session invitation event (session %s from %s)", sid, from);
    return 0;
}
static ABI int32_t np_webapi_request(int64_t ctx, const char *group, const char *path, int32_t method,
                                      uint64_t a5, uint64_t a6, uint64_t a7) {
    (void)ctx;
    if (net_log) LOG("PSN: web API request %s %s (method %d) a5=%#llx a6=%#llx a7=%#llx",
                     group ? group : "-", path ? path : "-", method,
                     (unsigned long long)a5, (unsigned long long)a6, (unsigned long long)a7);
    if (!group || !path || !(strstr(group, "userProfile") || strstr(group, "sessionInvitation"))) return (int32_t)0x80550006;
    WebReq *slot = NULL;
    for (int i = 0; i < 8; ++i) if (!web_reqs[i].used) { slot = &web_reqs[i]; break; }
    if (!slot) return (int32_t)0x80550006;
    int64_t id = __atomic_fetch_add(&next_request, 1, __ATOMIC_RELAXED);
    *slot = (WebReq){.used = 1, .id = id, .presence = strstr(path, "/presence/gameStatus") != NULL && method == 2};
    if (strstr(group, "sessionInvitation")) {
        session_answer(slot, path, method);
    } else if (strstr(path, "/profiles")) {
        const char *ids = strstr(path, "accountIds=");
        profile_json(slot->body, sizeof slot->body, ids ? ids + 11 : "");
    } else if (strstr(path, "/friendList")) {
        friend_list_json(slot->body, sizeof slot->body);
    } else snprintf(slot->body, sizeof slot->body, "{}");
    if (!strstr(group, "sessionInvitation")) slot->len = strlen(slot->body);
    /* Argument 6 is the int64 request id the game reads back. It sits in guest memory. */
    int stored = 0;
    if (a6 > 0x10000 && (a6 & 7) == 0) { *(int64_t *)a6 = id; stored = 1; }
    if (net_log) LOG("PSN: profile stored id %lld (%s), %zu bytes: %.200s", (long long)id, stored ? "ok" : "nowhere", slot->len, slot->body);
    return 0;
}
static WebReq *web_req(int64_t id) {
    for (int i = 0; i < 8; ++i) if (web_reqs[i].used && web_reqs[i].id == id) return &web_reqs[i];
    return NULL;
}
static ABI int32_t np_webapi_send2(int64_t id, const void *data, uint64_t size, int32_t *option) {
    if (net_log) LOG("PSN: web API send %lld option %p, %llu bytes", (long long)id, (void *)option, (unsigned long long)size);
    WebReq *sent = web_req(id);
    if (!sent) return (int32_t)0x80550006;
    if (sent->presence && data && size) presence_store((const char *)data, (size_t)size);
    if (sent->session && data) session_send(sent, (const char *)data, (size_t)size);
    if ((uintptr_t)option > 0x10000) *option = 200; /* httpStatus is the first field */
    return 0;
}
static ABI int32_t np_webapi_read(int64_t id, void *buf, uint64_t size) {
    WebReq *r = web_req(id);
    if (!r || !buf) return (int32_t)0x80550006;
    size_t left = r->read_at < r->len ? r->len - r->read_at : 0;
    size_t n = size < left ? (size_t)size : left;
    if (n) memcpy(buf, r->body + r->read_at, n);
    r->read_at += n;
    if (net_log) LOG("PSN: web API read %lld -> %zu", (long long)id, n);
    return (int32_t)n;
}
static ABI int32_t np_webapi_delete_request(int64_t id) {
    WebReq *r = web_req(id);
    if (r) r->used = 0;
    return 0;
}

/* ---- sceHttp: plain HTTP/1.0 to the online server ---- */
#define MAX_HTTP 64
typedef struct {
    int used, kind; /* 1 template, 2 connection, 3 request */
    int parent;
    char url[512], method[16], headers[2048];
    char *response; size_t response_size, body_at, read_at;
    int status, sent, epoll, nonblocking, redirect_pending; void *user_arg;
    int32_t transport_error;
    pthread_t worker; int worker_started;
    void *redirect_cb, *redirect_arg; /* sceHttpSetRedirectCallback, inherited from the parents */
} Http;
typedef int32_t (ABI *HttpRedirectCallback)(int32_t request, int32_t status, int32_t *method,
                                             const char *location, void *arg);
static Http https[MAX_HTTP];
typedef struct { uint32_t events, detail; int id; void *user_arg; } HttpEvent;
static int http_new(int kind, int parent) {
    pthread_mutex_lock(&lock);
    int id = 0;
    for (int i = 1; i < MAX_HTTP; ++i) if (!https[i].used) { id = i; break; }
    if (id) { memset(&https[id], 0, sizeof https[id]); https[id].used = 1; https[id].kind = kind; https[id].parent = parent; }
    pthread_mutex_unlock(&lock);
    return id ? id : (int32_t)0x80431022;
}
static Http *http_get(int id) { return id > 0 && id < MAX_HTTP && https[id].used ? &https[id] : NULL; }
static int32_t http_ready_error(Http *h, int id) {
    (void)id;
    const int state = __atomic_load_n(&h->sent, __ATOMIC_ACQUIRE);
    if (state < 0) return (int32_t)0x80431082; /* EAGAIN: asynchronous operation pending */
    if (state == 0) return (int32_t)0x80431065; /* BEFORE_SEND */
    return h->transport_error;
}
static int http_nonblocking(Http *h) {
    for (Http *at = h; at; at = http_get(at->parent)) {
        if (at->nonblocking) return 1;
        if (!at->parent) break;
    }
    return 0;
}
static void http_dispatch_redirect(int id) {
    Http *h = http_get(id);
    if (!h || !h->redirect_pending) return;
    /* Clear first: ProtoHttp's callback queries headers on this same request. */
    h->redirect_pending = 0;
    void *cb = NULL, *arg = NULL;
    for (Http *at = h; at && !cb; at = http_get(at->parent)) {
        cb = at->redirect_cb; arg = at->redirect_arg;
        if (!at->parent) break;
    }
    char location[1024] = "";
    char *buf = h->response;
    for (char *line = strstr(buf, "\r\n"); line && line < buf + h->body_at;
         line = strstr(line + 2, "\r\n")) {
        if (strncasecmp(line + 2, "Location:", 9)) continue;
        const char *v = line + 11;
        while (*v == ' ' || *v == '\t') ++v;
        const char *e = strstr(v, "\r\n");
        snprintf(location, sizeof location, "%.*s", (int)(e ? e - v : (long)strlen(v)), v);
        break;
    }
    if (cb && location[0]) {
        int32_t method = !strcmp(h->method, "POST") ? 1 : 0;
        const int32_t result = ((HttpRedirectCallback)cb)(id, h->status, &method, location, arg);
        LOG("http %d: redirect callback -> %d", id, result);
    }
}
static ABI int32_t http_init(int mem, int ssl, uint64_t size) { (void)mem; (void)ssl; (void)size; configure(); return 1; }
static ABI int32_t http_template(int ctx, const char *agent, int ver, int proxy) { (void)ctx; (void)ver; (void)proxy; LOG("http template agent \"%s\"", agent ? agent : ""); return http_new(1, 0); }
static ABI int32_t http_connection(int tmpl, const char *url, int keep) {
    (void)keep; int id = http_new(2, tmpl);
    if (id > 0 && url) snprintf(https[id].url, sizeof https[id].url, "%s", url);
    return id;
}
static ABI int32_t http_request2(int conn, const char *method, const char *url, uint64_t length) {
    (void)length; int id = http_new(3, conn);
    if (id > 0) {
        snprintf(https[id].method, sizeof https[id].method, "%s", method ? method : "GET");
        snprintf(https[id].url, sizeof https[id].url, "%s", url ? url : "");
        const char *query = strchr(https[id].url, '?');
        LOG("http request %d %s %.*s", id, https[id].method,
            (int)(query ? query - https[id].url : (long)strlen(https[id].url)), https[id].url);
    }
    return id;
}
static ABI int32_t http_request(int conn, int method, const char *url, uint64_t length) {
    static const char *const names[] = {"GET", "POST", "HEAD", "OPTIONS", "PUT", "DELETE", "TRACE", "CONNECT"};
    return http_request2(conn, method >= 0 && method < 8 ? names[method] : "GET", url, length);
}
static ABI int32_t http_add_header(int id, const char *name, const char *value, int mode) {
    (void)mode; Http *h = http_get(id); if (!h || !name) return (int32_t)0x80431022;
    const size_t at = strlen(h->headers);
    snprintf(h->headers + at, sizeof h->headers - at, "%s: %s\r\n", name, value ? value : "");
    return 0;
}
static int http_connect(HostSocket s, const struct sockaddr_in *addr) {
    Socket temporary = {.s = s};
    if (set_nonblocking(&temporary, 1)) return -1;
    int result = connect(s, (const struct sockaddr *)addr, sizeof *addr);
    if (result != 0) {
        int error = host_errno();
        if (error != 35 && error != 36) return -1;
#ifdef _WIN32
        WSAPOLLFD fd = {.fd = s, .events = POLLOUT};
        result = WSAPoll(&fd, 1, 5000);
#else
        struct pollfd fd = {.fd = s, .events = POLLOUT};
        result = poll(&fd, 1, 5000);
#endif
        int pending = 0; socklen_t length = sizeof pending;
        if (result <= 0 || getsockopt(s, SOL_SOCKET, SO_ERROR, (char *)&pending, &length) || pending) return -1;
    }
    if (set_nonblocking(&temporary, 0)) return -1;
#ifdef _WIN32
    const DWORD timeout = 5000;
#else
    const struct timeval timeout = {.tv_sec = 5};
#endif
    if (setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char *)&timeout, sizeof timeout) ||
        setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, (const char *)&timeout, sizeof timeout)) return -1;
    return 0;
}
static int http_send_all(HostSocket s, const void *data, uint64_t size) {
    const char *bytes = data;
    while (size) {
        int count = size > 65536 ? 65536 : (int)size;
        const long sent = send(s, bytes, count, host_flags(0));
        if (sent <= 0) return -1;
        bytes += sent; size -= (uint64_t)sent;
    }
    return 0;
}
static int32_t http_perform(int id, const void *body, uint64_t size) {
    Http *h = http_get(id); if (!h) return (int32_t)0x80431022;
    /* scheme://host[:port]/path; the server's plain-HTTP listener has the URL's port. */
    const char *url = h->url, *p = strstr(url, "://");
    const int https_scheme = !strncmp(url, "https", 5);
    p = p ? p + 3 : url;
    char host[256]; int port = https_scheme ? 443 : 80;
    const char *slash = strchr(p, '/'), *colon = strchr(p, ':');
    const size_t host_len = (size_t)((colon && (!slash || colon < slash) ? colon : slash ? slash : p + strlen(p)) - p);
    snprintf(host, sizeof host, "%.*s", (int)host_len, p);
    if (colon && (!slash || colon < slash)) port = atoi(colon + 1);
    const char *path = slash ? slash : "/";
    uint32_t addr = 0;
    if (resolver_ntoa(1, host, &addr, 0, 0, 0) != 0) { h->status = 0; LOG("http %d: %s refused", id, host); return (int32_t)0x80431063; }
    HostSocket s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons((uint16_t)port), .sin_addr.s_addr = addr};
    remap_port(&a);
    if (s == BAD_SOCKET || http_connect(s, &a) != 0) {
        if (s != BAD_SOCKET) close_socket(s);
        LOG("http %d: cannot reach the online server on port %d", id, port);
        return (int32_t)0x80431063;
    }
    char head[4096];
    char psn_name[20]; online_id(psn_name);
    /* Metadata for our local PSN replacement. It binds OAuth and Blaze to the
     * same simulated account without relying on the TCP peer's IP (NAT). */
    const int n = snprintf(head, sizeof head, "%s %s HTTP/1.0\r\nHost: %s\r\n%s"
        "X-UFC3-Psn-Id: %llu\r\nX-UFC3-Online-Id: %s\r\nContent-Length: %llu\r\nConnection: close\r\n\r\n",
        h->method, path, host, h->headers, (unsigned long long)account_id(), psn_name,
        (unsigned long long)(body ? size : 0));
    if (n < 0 || (size_t)n >= sizeof head || http_send_all(s, head, (uint64_t)n) ||
        (body && size && http_send_all(s, body, size))) {
        close_socket(s);
        return (int32_t)0x80431063;
    }
    size_t cap = 65536, used = 0; char *buf = malloc(cap);
    if (!buf) { close_socket(s); return (int32_t)0x80431022; }
    for (;;) {
        if (used + 4096 > cap) {
            if (cap >= 2 * 1024 * 1024) { free(buf); close_socket(s); return (int32_t)0x80431022; }
            cap *= 2;
            char *grown = realloc(buf, cap);
            if (!grown) { free(buf); close_socket(s); return (int32_t)0x80431022; }
            buf = grown;
        }
        const long r = recv(s, buf + used, (int)(cap - used - 1), 0);
        if (r < 0) { free(buf); close_socket(s); return (int32_t)0x80431063; }
        if (r == 0) break;
        used += (size_t)r;
    }
    close_socket(s);
    buf[used] = 0;
    h->response = buf; h->response_size = used;
    char *end = strstr(buf, "\r\n\r\n");
    h->body_at = end ? (size_t)(end - buf) + 4 : used;
    h->status = used > 12 ? atoi(buf + 9) : 0;
    const char *query = strchr(path, '?');
    LOG("http %d: %s %s:%d%.*s -> %d, %zu bytes", id, h->method, host, port,
        (int)(query ? query - path : (long)strlen(path)), path, h->status, used - h->body_at);
    /* The local redirect URI is consumed by the game. SendRequest delivers its callback when
     * the nonblocking caller retries a completed transfer, before returning success. */
    if (h->status == 301 || h->status == 302 || h->status == 303 || h->status == 307) {
        h->redirect_pending = 1;
    }
    if (h->epoll) {
        /* Non-blocking callers wait for IN on the epoll set with sceHttpSetEpoll. */
    }
    return 0;
}
typedef struct { int id; void *body; uint64_t size; } HttpWork;
static void *http_worker(void *ptr) {
    HttpWork *work = ptr;
    Http *h = http_get(work->id);
    h->transport_error = http_perform(work->id, work->body, work->size);
    free(work->body);
    free(work);
    /* Publishes the response as well as its status/error to polling threads. */
    __atomic_store_n(&h->sent, 1, __ATOMIC_RELEASE);
    return NULL;
}
static ABI int32_t http_send(int id, const void *body, uint64_t size) {
    Http *h = http_get(id); if (!h) return (int32_t)0x80431022;
    const int state = __atomic_load_n(&h->sent, __ATOMIC_ACQUIRE);
    if (state < 0) return (int32_t)0x80431082;
    if (state > 0) {
        const int32_t error = h->transport_error;
        if (!error) http_dispatch_redirect(id);
        return error;
    }
    if (http_nonblocking(h)) {
        if (size > 1024 * 1024) return (int32_t)0x80431022;
        HttpWork *work = calloc(1, sizeof *work);
        if (!work) return (int32_t)0x80431022;
        work->id = id;
        work->size = body ? size : 0;
        if (work->size) {
            work->body = malloc((size_t)work->size);
            if (!work->body) { free(work); return (int32_t)0x80431022; }
            memcpy(work->body, body, (size_t)work->size);
        }
        __atomic_store_n(&h->sent, -1, __ATOMIC_RELEASE);
        if (pthread_create(&h->worker, NULL, http_worker, work) != 0) {
            __atomic_store_n(&h->sent, 0, __ATOMIC_RELEASE);
            free(work->body); free(work);
            return (int32_t)0x80431022;
        }
        h->worker_started = 1;
        return (int32_t)0x80431082;
    }
    h->transport_error = http_perform(id, body, size);
    __atomic_store_n(&h->sent, 1, __ATOMIC_RELEASE);
    const int32_t error = h->transport_error;
    if (!error) http_dispatch_redirect(id);
    return error;
}
static ABI int32_t http_status(int id, int *status) {
    Http *h = http_get(id); if (!h || !status) return (int32_t)0x80431022;
    const int32_t error = http_ready_error(h, id);
    /* UFC's ProtoHttpPS4 explicitly retries BEFORE_SEND while waiting for the status line;
     * it treats EAGAIN here as fatal (guest +0x131499a). Body reads still use EAGAIN. */
    if (error) return (uint32_t)error == 0x80431082 ? (int32_t)0x80431065 : error;
    h = http_get(id); if (!h) return (int32_t)0x80431022;
    *status = h->status;
    LOG("http %d: status %d asked", id, h->status);
    return 0;
}
static ABI int32_t http_length(int id, int *result, uint64_t *length) {
    Http *h = http_get(id); if (!h) return (int32_t)0x80431022;
    const int32_t error = http_ready_error(h, id); if (error) return error;
    if (result) *result = 0;
    if (length) *length = h->response ? h->response_size - h->body_at : 0;
    return 0;
}
static ABI int32_t http_read(int id, void *data, uint64_t size) {
    Http *h = http_get(id); if (!h) return (int32_t)0x80431022;
    const int32_t error = http_ready_error(h, id); if (error) return error;
    if (!h->response) return h->transport_error ? h->transport_error : (int32_t)0x80431022;
    const size_t left = h->response_size - h->body_at - h->read_at;
    const size_t n = left < size ? left : (size_t)size;
    memcpy(data, h->response + h->body_at + h->read_at, n);
    h->read_at += n;
    LOG("http %d: read %zu", id, n);
    return (int32_t)n;
}
static ABI int32_t http_all_headers(int id, char **header, uint64_t *size) {
    Http *h = http_get(id); if (!h) return (int32_t)0x80431022;
    const int32_t error = http_ready_error(h, id); if (error) return error;
    if (!h->response) return h->transport_error ? h->transport_error : (int32_t)0x80431022;
    if (header) *header = h->response;
    if (size) *size = h->body_at;
    LOG("http %d: headers asked (%zu bytes)", id, h->body_at);
    return 0;
}
static ABI int32_t http_parse_header(const char *header, uint64_t size, const char *field,
                                    const char **value, uint64_t *length) {
    if (!header) return (int32_t)0x80432060;
    if (!field || !value || !length || !*field) return (int32_t)0x804321fe;
    const size_t field_size = strlen(field);
    for (uint64_t at = 0; at < size;) {
        uint64_t end = at;
        while (end < size && header[end] != '\n') ++end;
        if (end - at > field_size && header[at + field_size] == ':' &&
            !strncasecmp(header + at, field, field_size)) {
            uint64_t first = at + field_size + 1, last = end;
            while (first < last && (header[first] == ' ' || header[first] == '\t')) ++first;
            if (last > first && header[last - 1] == '\r') --last;
            *value = header + first;
            *length = last - first;
            LOG("http parse header %s: found (%llu bytes)", field, (unsigned long long)*length);
            return 0;
        }
        at = end + 1;
    }
    LOG("http parse header %s: not found", field);
    return (int32_t)0x80432025;
}
static ABI int32_t http_delete(int id) {
    Http *h = http_get(id);
    if (h) {
        if (h->worker_started) pthread_join(h->worker, NULL);
        free(h->response); h->used = 0;
    }
    LOG("http %d: deleted", id);
    return 0;
}
static ABI int32_t http_ok(void) { return 0; }
static ABI int32_t http_set_nonblock(int id, int enabled) {
    Http *h = http_get(id); if (!h) return (int32_t)0x80431022;
    h->nonblocking = enabled != 0;
    LOG("http %d: nonblocking %d", id, h->nonblocking);
    return 0;
}
static ABI int32_t http_set_redirect(int id, void *cb, void *arg) {
    Http *h = http_get(id); if (!h) return (int32_t)0x80431022;
    h->redirect_cb = cb; h->redirect_arg = arg;
    LOG("http %d: redirect callback set", id);
    return 0;
}
static ABI int32_t http_epoll_create(int ctx, void **handle) { (void)ctx; if (handle) *handle = (void *)(uintptr_t)0x1000; return 0; }
static ABI int32_t http_set_epoll(int id, void *handle, void *arg) { Http *h = http_get(id); if (h) { h->epoll = 1; h->user_arg = arg; } (void)handle; return 0; }
static ABI int32_t http_wait(void *handle, HttpEvent *events, int max, int32_t timeout) {
    (void)handle;
    int n = 0;
    pthread_mutex_lock(&lock);
    for (int i = 1; i < MAX_HTTP && n < max; ++i)
        if (https[i].used && https[i].kind == 3 && https[i].epoll &&
            __atomic_load_n(&https[i].sent, __ATOMIC_ACQUIRE) == 1) {
            const uint32_t bits = https[i].transport_error ? 8u : 0x10003u;
            events[n++] = (HttpEvent){.events = bits, .detail = bits,
                                      .id = i, .user_arg = https[i].user_arg};
            __atomic_store_n(&https[i].sent, 2, __ATOMIC_RELEASE); /* reported once */
        }
    pthread_mutex_unlock(&lock);
    if (!n && timeout > 0) platform_sleep_ns((uint64_t)(timeout < 100000 ? timeout : 100000) * 1000ull);
    return n;
}
static ABI int32_t http_errno(int id, int *err) { (void)id; if (err) *err = 0; return 0; }

static const RuntimeExport exports[] = {
    {"sceNetInit", net_init}, {"sceNetTerm", net_term}, {"sceNetErrnoLoc", net_errno_loc},
    {"sceNetSocket", net_socket}, {"sceNetSocketClose", net_close}, {"sceNetBind", net_bind},
    {"sceNetListen", net_listen}, {"sceNetAccept", net_accept}, {"sceNetConnect", net_connect},
    {"sceNetSend", net_send}, {"sceNetSendto", net_sendto}, {"sceNetRecv", net_recv},
    {"sceNetRecvfrom", net_recvfrom}, {"sceNetShutdown", net_shutdown}, {"sceNetSetsockopt", net_setsockopt},
    {"sceNetGetsockopt", net_getsockopt}, {"sceNetGetsockname", net_getsockname},
    {"sceNetGetpeername", net_getpeername}, {"sceNetSocketAbort", net_abort},
    {"sceNetEpollCreate", net_epoll_create}, {"sceNetEpollDestroy", net_epoll_destroy},
    {"sceNetEpollControl", net_epoll_control}, {"sceNetEpollWait", net_epoll_wait},
    {"sceNetEpollAbort", net_epoll_abort},
    {"sceNetResolverCreate", resolver_create}, {"sceNetResolverDestroy", resolver_destroy},
    {"sceNetResolverStartNtoa", resolver_ntoa}, {"sceNetResolverStartAton", resolver_aton},
    {"sceNetResolverGetError", resolver_get_error}, {"sceNetResolverAbort", resolver_abort},
    {"sceNetCtlInit", netctl_init}, {"sceNetCtlTerm", netctl_term}, {"sceNetCtlGetState", netctl_state},
    {"sceNetCtlGetInfo", netctl_info}, {"sceNetCtlGetNatInfo", netctl_nat},
    {"sceNetCtlRegisterCallback", netctl_register}, {"sceNetCtlCheckCallback", netctl_ok},
    {"sceNetCtlUnregisterCallback", netctl_ok}, {"sceNetCtlGetResult", netctl_result},
    {"sceNetCtlRegisterCallbackForNpToolkit", netctl_register}, {"sceNetCtlCheckCallbackForNpToolkit", netctl_ok},
    {"sceNetCtlUnregisterCallbackForNpToolkit", netctl_ok},
    {"sceNpGetState", np_state}, {"sceNpGetOnlineId", np_online_id}, {"sceNpGetNpId", np_np_id},
    {"sceNpGetAccountIdA", np_account_id}, {"sceNpGetAccountCountryA", np_country},
    {"sceNpGetAccountId", np_account_id_online}, {"sceNpGetAccountCountry", np_country_online},
    {"sceNpGetAccountLanguage", np_language_online},
    {"sceNpCreateAsyncRequest", np_request}, {"sceNpCreateRequest", np_request}, {"sceNpDeleteRequest", np_ok},
    {"sceNpAbortRequest", np_ok}, {"sceNpPollAsync", np_poll}, {"sceNpWaitAsync", np_wait},
    {"sceNpCheckNpAvailabilityA", np_availability}, {"sceNpCheckNpAvailability", np_availability},
    {"sceNpCheckPlus", np_check_plus}, {"sceNpGetParentalControlInfoA", np_parental},
    /* fifa14 (2013 SDK): the older entry point, (req, const SceNpOnlineId *, age, info); the
     * second argument is not read, so the same answer fits. Offline it says "signed out", which
     * made the game refuse to sign in to EA servers. */
    {"sceNpGetParentalControlInfo", np_parental},
    /* fifa14 (2013 SDK): sceNpRegisterStateCallback returns 0 on success (the offline table's
     * callback id made the game's sign-in fail: "test eax, eax; jne error"); the game then reads
     * sceNpGetState itself. No state change is ever reported, so the callback is not needed. */
    {"sceNpRegisterStateCallback", np_ok}, {"sceNpUnregisterStateCallback", np_ok},
    {"sceNpCheckCallback", np_ok}, {"sceNpSetNpTitleId", np_ok},
    {"sceNpGetUserIdByAccountId", np_user_by_account},
    {"sceNpAuthCreateAsyncRequest", np_request}, {"sceNpAuthDeleteRequest", np_ok},
    {"sceNpAuthAbortRequest", np_ok}, {"sceNpAuthPollAsync", np_poll}, {"sceNpAuthWaitAsync", np_wait},
    {"sceNpAuthGetAuthorizationCodeA", np_auth_code}, {"sceNpAuthGetAuthorizationCode", np_auth_code},
    {"sceNpWebApiCreateContext", np_webapi_context}, {"sceNpWebApiCreateContextA", np_webapi_context},
    {"sceNpWebApiCreateRequest", np_webapi_request}, {"sceNpWebApiDeleteRequest", np_webapi_delete_request},
    {"sceNpWebApiReadData", np_webapi_read}, {"sceNpWebApiSendRequest", np_webapi_send2},
    {"sceNpWebApiSendRequest2", np_webapi_send2},
    /* fifa14 (see np_webapi_status) */
    {"sceNpWebApiGetHttpStatusCode", np_webapi_status},
    {"sceNpWebApiUtilityParseNpId", np_webapi_parse_npid},
    {"sceSystemServiceReceiveEvent", net_system_event}, {"sceSystemServiceGetStatus", net_system_status},
    {"sceNpWebApiCreatePushEventFilter", np_webapi_push_filter},
    {"sceNpWebApiCreateServicePushEventFilter", np_webapi_service_filter},
    {"sceNpWebApiRegisterPushEventCallback", np_webapi_push_callback},
    {"sceNpWebApiRegisterServicePushEventCallback", np_webapi_push_callback},
    {"sceNpWebApiDeletePushEventFilter", np_webapi_ok}, {"sceNpWebApiDeleteServicePushEventFilter", np_webapi_ok},
    {"sceNpWebApiUnregisterPushEventCallback", np_webapi_ok},
    {"sceNpWebApiUnregisterServicePushEventCallback", np_webapi_ok},
    {"sceHttpInit", http_init}, {"sceHttpCreateTemplate", http_template},
    {"sceHttpCreateConnectionWithURL", http_connection}, {"sceHttpCreateRequestWithURL", http_request},
    {"sceHttpCreateRequestWithURL2", http_request2}, {"sceHttpAddRequestHeader", http_add_header},
    {"sceHttpSendRequest", http_send}, {"sceHttpGetStatusCode", http_status},
    {"sceHttpGetResponseContentLength", http_length}, {"sceHttpReadData", http_read},
    {"sceHttpGetAllResponseHeaders", http_all_headers}, {"sceHttpDeleteRequest", http_delete},
    {"sceHttpParseResponseHeader", http_parse_header},
    {"sceHttpDeleteConnection", http_delete}, {"sceHttpDeleteTemplate", http_delete},
    {"sceHttpCreateEpoll", http_epoll_create}, {"sceHttpSetEpoll", http_set_epoll},
    {"sceHttpUnsetEpoll", http_ok}, {"sceHttpWaitRequest", http_wait}, {"sceHttpSetNonblock", http_set_nonblock},
    {"sceHttpGetLastErrno", http_errno}, {"sceHttpSetRedirectCallback", http_set_redirect}, {"sceHttpsGetSslError", http_errno},
};

uintptr_t runtime_net_resolve(const char *name) {
    configure();
    if (!online) return 0;
    return RUNTIME_LOOKUP(exports, name);
}
