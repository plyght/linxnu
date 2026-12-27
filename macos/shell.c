#include "port.h"
#include "address.h"
#if defined(__APPLE__) && defined(WAYLAND_EGL) && (defined(LINXNU_CLIENT_EGL) || defined(LINXNU_WINIT))
#include "../wayland/egl.h"
#endif
#ifdef LINXNU_THREADS
#include "../threads/runtime.h"
#endif
#if defined(LINXNU_WINIT_ROOT) || defined(LINXNU_QT_ROOT)
#define LINXNU_UI_ROOT
#endif
#if defined(LINXNU_WINIT) || defined(LINXNU_QT_ROOT)
#include "../core/host.h"
#include "session.h"
#endif
#if defined(LINXNU_UI_ROOT) || defined(LINXNU_NIRI_ROOT) || defined(LINXNU_BUS)
#include "channel.h"
#endif
#ifdef LINXNU_DESKTOP
#include "events.h"
static syscall_fn ram_call;
#ifdef LINXNU_BUS
#include "../core/host.h"
static int bus_control = -1;
#endif
#if defined(LINXNU_BUS) || defined(LINXNU_QT)
static int bus_fd = -1, bus_pid;
static int requested_owner[2];
#endif
#ifdef LINXNU_QT
#include "channel.h"
#include "qt_files.h"
static int qt_control = -1;
static int qt_terminal;
#ifdef LINXNU_QT_EGL
static int qt_sidebar;
#endif
static int qt_streams[STREAM_COUNT] = {-1, -1, -1, -1, -1, -1, -1};
#endif
#if defined(LINXNU_WINIT) || defined(LINXNU_QT)
#include "disposition.h"
#include "winit.h"
extern const char code_begin[] __asm__("_app_code_begin");
extern const char code_end[] __asm__("_app_code_end");
int desktop_assets(syscall_fn);
#endif
#endif
#ifdef SESSION
#include "session.h"
static int command_services;
#ifdef LINXNU_DESKTOP_COMMANDS
#include "events.h"
static int command_events, command_requests = -1, broker_pid;
#if defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)
static int command_resumed;
#endif
#endif
#endif
#ifdef LINXNU_NIRI_ROOT
#ifdef __APPLE__
#include <util.h>
#else
#include <pty.h>
#endif
#include <sys/ioctl.h>
#endif
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#if defined(BUNDLE) || defined(LINXNU_CLIENT_EGL)
void *egl_slots[256] __asm__("_lx_egl_slots");
int gtk_active __asm__("_lx_gtk_active");
#endif
#if defined(LINXNU_CLIENT_EGL) && defined(LINXNU_DESKTOP_COMMANDS)
int session_graphics;
#endif
#ifdef BUNDLE
static _Noreturn void reject_graphics(void) {
    _exit(126);
}
#endif

#ifdef LINXNU_DISPLAY_FIXTURE
#include "../threads/events_server.h"
#endif

typedef unsigned long word;
#if defined(LINXNU_DESKTOP) || defined(LINXNU_DESKTOP_COMMANDS)
static int linux_owner[2];
#ifdef LINXNU_UI_ROOT
static struct session_profile desktop_profile;
#endif

static int read_owner(void) {
    long ids[4];
    for (int i = 0; i < 4; ++i) {
#ifdef LINXNU_DESKTOP_COMMANDS
        slot request[9] = {[8] = 174 + i};
        ids[i] = session_call(request);
#else
        long request[6] = {0};
        ids[i] = ram_call(174 + i, request);
#endif
        if (ids[i] < 0 || ids[i] > INT_MAX) return -1;
    }
    if (ids[0] != ids[1] || ids[2] != ids[3] || (ids[0] == 0) != (ids[2] == 0)) return -1;
    linux_owner[0] = (int)ids[0];
    linux_owner[1] = (int)ids[2];
#ifdef LINXNU_UI_ROOT
    if (linux_owner[0] && root_client_profile(ids[0], &desktop_profile)) return -1;
#endif
#if defined(LINXNU_BUS) || defined(LINXNU_QT)
    if (bus_fd >= 0 && memcmp(requested_owner, linux_owner, sizeof linux_owner)) return -1;
    if (bus_fd >= 0 && linux_owner[0]) {
        int flags = 0;
#ifdef MSG_NOSIGNAL
        flags = MSG_NOSIGNAL;
#endif
        ssize_t n;
        do n = send(bus_fd, linux_owner, sizeof linux_owner, flags); while (n < 0 && errno == EINTR);
        if (n != sizeof linux_owner) return -1;
    }
#endif
#ifdef LINXNU_BUS
    if (bus_control >= 0 && memcmp(requested_owner, linux_owner, sizeof linux_owner)) return -1;
#endif
    desktop_identity(linux_owner[0], linux_owner[1]);
    return 0;
}
#endif
enum { PAGE = 16384, STACK = 4 << 20 };
extern unsigned char ash_text[] __asm__("_ash_text");
extern unsigned char ash_text_end[] __asm__("_ash_text_end");
extern unsigned char ash_data[] __asm__("_ash_data");
extern unsigned char ash_data_end[] __asm__("_ash_data_end");
extern unsigned char ash_start[] __asm__("_ash_start");
extern long enter_ash(word *) __asm__("_enter_ash");
long ash_syscall(const word *) __asm__("_ash_syscall");

static unsigned char *stack;
static service_fn dispatch;
#ifdef SESSION
static enum session_io session_mode;
static const int *service_channels;
#ifdef LINXNU_SESSION_RW
static int preflight[DESKTOP_PEERS + 1];
#endif
#else
static int interactive;
#endif
static int exit_status = 125;

static int inside(word p, word n, word base, word length) {
    return p >= base && n <= length && p - base <= length - n;
}

#ifdef DISTRO
#include "distro.h"
#ifdef PLAN
#include "../loader/runtime.h"
#elif defined(GLIBC)
#include "glibc.h"
#endif
#endif

static int valid(word p, word n, int write_access) {
#ifdef DISTRO
    if (write_access && distro_readonly(p, n)) return 0;
#ifdef GLIBC
    if (write_access && glibc_readonly(p, n)) return 0;
#endif
#endif
#ifdef BUNDLE
    if (inside(p, n, (word)stack, STACK) || active_range(p, n, write_access)) return 1;
#else
    if (inside(p, n, (word)stack, STACK) ||
        inside(p, n, (word)ash_data, (word)ash_data_end - (word)ash_data)) return 1;
    if (!write_access && inside(p, n, (word)ash_text, (word)ash_text_end - (word)ash_text)) return 1;
#endif
#if defined(LINXNU_DESKTOP) || defined(LINXNU_DESKTOP_COMMANDS)
    if (desktop_events_valid(p, n, write_access)) return 1;
#endif
    return memory_valid(p, n, write_access);
}

#if defined(LINXNU_WINIT) || defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
#ifdef LINXNU_TRACE_FAULT
#include "fault.h"
#endif
static long mapped_read(const word *request) {
#ifdef LINXNU_DESKTOP_COMMANDS
    return session_call(request);
#else
    return dispatch(request, valid, NULL, NULL);
#endif
}

static int read_only_source(word fd, word *info) {
    if (!(info[2] & 0222)) return 1;
    if (info[2] & 0022) return 0;
#if defined(LINXNU_UI_ROOT) || defined(LINXNU_DESKTOP_COMMANDS)
    enum { FACCESSAT2 = 439, EMPTY_PATH = 0x1000, WRITE_ACCESS = 2 };
    unsigned owner = (unsigned)info[3];
#ifdef LINXNU_DESKTOP_COMMANDS
    info[0] = 0;
    word check[9] = {fd, (word)info, WRITE_ACCESS, EMPTY_PATH, [8] = FACCESSAT2};
    long status = mapped_read(check);
#else
    word descriptor[9] = {fd, [8] = STREAM_FD};
    long source = dispatch(descriptor, NULL, NULL, NULL);
    if (source < 0) return 0;
    long args[6] = {source, (long)"", WRITE_ACCESS, EMPTY_PATH};
    long status = ram_call(FACCESSAT2, args);
#endif
    return status == -30 || (status == -13 && owner != (unsigned)linux_owner[0]);
#else
    (void)fd;
    return 0;
#endif
}

static long mapped_file(const word *r) {
    word length = r[1], offset = r[5];
    if (!length || length > 64ul << 20 || offset % PAGE || offset > 0x7ffffffffffffffful - length)
        return -22;
    word flags = r[3] & ~0x4000ul;
    int shared = flags == 1 && r[2] == 1;
    if (r[2] & ~3ul || (!shared && flags != 2)) return -13;
    word request[9] = {0, length};
    long addr = memory_file(length);
    if (addr < 0) return addr;
    request[0] = (word)addr;
    word stat[9] = {r[4], (word)addr, [8] = 80};
    long rc = mapped_read(stat);
    if (rc < 0) goto failed;
    word *info = (word *)addr;
    if ((info[2] & 0170000) != 0100000 || (shared && !read_only_source(r[4], info))) {
        rc = -13;
        goto failed;
    }
    memset((void *)addr, 0, 128);
    for (word done = 0; done < length;) {
        word read[9] = {r[4], (word)addr + done, length - done, offset + done, [8] = 67};
        rc = mapped_read(read);
        if (rc <= 0) {
            if (!rc && (!done || page_end(done) < length)) rc = -22;
            break;
        }
        done += (word)rc;
    }
    if (rc >= 0) {
        request[2] = r[2];
        request[8] = 226;
        rc = memory_call(request);
        if (!rc) return addr;
    }
failed:
    request[8] = 215;
    memory_call(request);
    return rc;
}
#endif

static long memory(const word *r) {
#ifdef LINXNU_DESKTOP_COMMANDS
    if ((command_services & SESSION_WAYLAND) && r[8] == 222 && !(r[3] & 32) &&
        r[4] >= 3 && r[4] < SESSION_MAX) return mapped_file(r);
#elif defined(LINXNU_WINIT) || defined(LINXNU_QT)
    if (r[8] == 222 && !(r[3] & 32) && r[4] >= 3 && r[4] < 64) return mapped_file(r);
#endif
#ifdef DISTRO
    if (r[8] == 226 && r[2] == 1 && (r[0] == (word)ash_data || r[0] == (word)distro_ld_data))
        return distro_protect(r[0], r[1]);
#endif
    return memory_call(r);
}

static long receive(unsigned char *dst) {
#ifdef LINXNU_QT
    (void)dst;
    return 0;
#else
    if (!dst) return 1;
    int c = getchar();
    if (c == EOF) return ferror(stdin) ? -5 : 0;
    *dst = (unsigned char)c;
    return 1;
#endif
}

static void send_bytes(int fd, const char *p, int n) {
#ifdef LINXNU_QT
    fd = 2;
#endif
    FILE *out = fd == 1 ? stdout : stderr;
    if (fwrite(p, 1, n, out) != (size_t)n || fflush(out)) exit(125);
}

static long vectors(const word *r) {
    if (r[2] > 64 || !valid(r[1], 16 * r[2], 0)) return -14;
    long total = 0;
    for (word i = 0; i < r[2]; ++i) {
        word args[9] = {r[0]};
        memcpy(args + 1, (const void *)(r[1] + 16 * i), 16);
        if (!args[2]) continue;
        args[8] = r[8] - 2;
        long n = dispatch(args, valid, receive, send_bytes);
        if (n < 0) return total ? total : n;
        total += n;
        if ((word)n < args[2]) break;
    }
    return total;
}

#ifdef LINXNU_NIRI_ROOT
static int private_terminal(void) {
    if (getsid(0) != getpid() || getpgrp() != getpid() || !lx_unnamed_socket(0, SOCK_STREAM))
        return 0;
    int master, slave;
    struct winsize size = {.ws_row = 24, .ws_col = 80};
    if (openpty(&master, &slave, NULL, NULL, &size)) return 0;
    int ok = master >= 3 && slave >= 3 && (!ioctl(slave, TIOCSCTTY, 0) || tcgetpgrp(slave) == getpid()) &&
             !tcsetpgrp(slave, getpid()) && desktop_share(0, 'T', master, -1) &&
             dup2(slave, 0) == 0 && dup2(slave, 1) == 1;
    close(master);
    close(slave);
    return ok;
}
#endif

#if defined(PLAN) && (!defined(SESSION) || defined(LINXNU_NIRI_ROOT))
static long pipe_action(const word *r) {
    if (r[3] != 8) return -22;
    if (r[0] != 13) return -38;
    word action[4] = {0};
    if (r[1]) {
        if (!valid(r[1], sizeof action, 0)) return -14;
        memcpy(action, (void *)r[1], sizeof action);
        if (action[0] > 1 || (action[1] & ~0x14000000ul)) return -38;
    }
    if (r[2] && !valid(r[2], sizeof action, 1)) return -14;
    struct sigaction current, next = {0};
    if (sigaction(SIGPIPE, NULL, &current)) return -22;
    if (current.sa_handler != SIG_DFL && current.sa_handler != SIG_IGN) return -38;
    if (r[1]) {
        next.sa_handler = action[0] ? SIG_IGN : SIG_DFL;
        next.sa_flags = (action[1] & 0x10000000) ? SA_RESTART : 0;
        sigemptyset(&next.sa_mask);
        if (sigaction(SIGPIPE, &next, NULL)) return -22;
    }
    if (r[2]) {
        word old[4] = {current.sa_handler == SIG_IGN, (current.sa_flags & SA_RESTART) ? 0x10000000 : 0};
        memcpy((void *)r[2], old, sizeof old);
    }
    return 0;
}
#endif

#ifdef LINXNU_DESKTOP
static long metadata(const word *r) {
    char path[4096];
    word i = 0;
    for (; i < sizeof path; ++i) {
        if (r[1] + i < r[1] || !valid(r[1] + i, 1, 0)) return -14;
        path[i] = *(const char *)(r[1] + i);
        if (!path[i]) break;
    }
    if (i == sizeof path) return -36;
    if ((int)r[0] != -100 && path[0] != '/') {
        if (r[8] == 79 && !i && (r[3] & 0x1000)) {
            word query[9] = {r[0], r[2], [8] = 80};
            return ash_syscall(query);
        }
        return -38;
    }
    long args[6] = {-100, (long)path, (long)r[2], (long)r[3]};
    if (r[8] == 48 || r[8] == 439) return ram_call(r[8], args);
    unsigned char data[4096] = {0};
    word n = r[8] == 78 ? r[3] : r[8] == 79 ? 128 : 256;
    if (!n || n > sizeof data) return -22;
    word target = r[8] == 291 ? 4 : 2;
    if (!valid(r[target], n, 1)) return -14;
    if (r[8] == 78 && !strcmp(path, "/proc/self/exe")) {
        size_t length = strlen(glibc_program);
        if (n > length) n = length;
        memcpy((void *)r[target], glibc_program, n);
        return (long)n;
    }
    args[target] = (long)data;
    long rc = ram_call(r[8], args);
    if (rc < 0) return rc;
    if (r[8] == 78) {
        if ((word)rc > n) return -5;
        n = (word)rc;
    }
    memcpy((void *)r[target], data, n);
    return rc;
}
#endif

long ash_syscall(const word *r) {
#ifdef GLIBC
    long result;
    if (glibc_call(r, &result)) return result;
#ifdef LINXNU_WINIT
    if (r[8] == 56 && (int)r[0] == -100 && !(r[2] & ~(word)02000000)) {
        const char *path = session_cursor_file(r[1], valid);
#ifdef LINXNU_WINIT_ROOT
        if (!path && glibc_path(r[1], SESSION_POND_CONFIG)) path = SESSION_POND_CONFIG;
#endif
        if (path) {
            word request[9] = {(word)path, r[2], [8] = STREAM_OPEN};
            return dispatch(request, NULL, NULL, NULL);
        }
    }
#endif
#ifdef LINXNU_BUS
    if (bus_control >= 0 && r[8] == 134 && r[0] == 15) return bus_action(r, valid);
    if (r[8] == 56 && (int)r[0] == -100 && !(r[2] & ~(word)(3 | 02000000))) {
        const char *paths[] = {"/dev/null", "/etc/passwd", "/etc/group", "/etc/nsswitch.conf"};
        for (size_t i = 0; i < sizeof paths / sizeof *paths; ++i) {
            if (!glibc_path(r[1], paths[i])) continue;
            if (i && (r[2] & 3)) return -13;
            word request[9] = {(word)paths[i], r[2], [8] = STREAM_OPEN};
            return dispatch(request, NULL, NULL, NULL);
        }
    }
#endif
#if defined(LINXNU_BUS) || defined(LINXNU_DESKTOP_COMMANDS)
    if (r[8] == 169) {
        if ((r[0] && !valid(r[0], 16, 1)) || (r[1] && !valid(r[1], 8, 1))) return -14;
        if (r[0]) {
            struct timespec ts;
            if (clock_gettime(CLOCK_REALTIME, &ts)) return -5;
            long fields[2] = {ts.tv_sec, ts.tv_nsec / 1000};
            memcpy((void *)r[0], fields, sizeof fields);
        }
        if (r[1]) memset((void *)r[1], 0, 8);
        return 0;
    }
#endif
#ifdef LINXNU_DESKTOP_COMMANDS
    if (r[8] == 222 && r[3] == SESSION_WAL_MAP) {
        if (!command_events && !desktop_events_start()) return -24;
        command_events = 1;
        return session_wal_map(r);
    }
    if (!command_events && (command_requests >= 0 || r[8] == 19 || r[8] == 20)) {
        switch (r[8]) {
        case 19: case 20: case 74: case 85: case 198: case 199:
        case 203: case 204: case 205: case 206: case 207: case 208: case 209: case 210:
            if (!desktop_events_start()) return -24;
            command_events = 1;
            break;
        }
    }
    if ((command_events || (command_requests >= 0 && r[8] == 261)) && desktop_events_call(r, valid, &result))
        return result;
#endif
#ifdef LINXNU_DESKTOP
    if (desktop_events_call(r, valid, &result)) {
#ifdef LINXNU_QT
        if (r[8] == 201 && !result && qt_control >= 0) {
            int ipc = desktop_listener_connect(DESKTOP_QS_IPC, 0);
            if (ipc >= 0) {
                int ok = desktop_share(qt_control, 'Q', ipc, -1);
                close(ipc);
                close(qt_control);
                qt_control = -1;
                if (!ok) return -5;
            }
        }
#endif
        return result;
    }
#ifdef LINXNU_QT
    if (r[8] == 71) return desktop_sendfile(r, ram_call, dispatch, valid);
    if (qt_files_call(r, ram_call, dispatch, valid, &result)) return result;
#endif
#endif
#endif
#ifdef LINXNU_NIRI_ROOT
    if (r[8] == 134 && r[0] == 13) return pipe_action(r);
#endif
#ifdef SESSION
    if (r[8] != 214 && r[8] != 215 && r[8] != 216 && r[8] != 222 && r[8] != 226 && r[8] != 233)
        return session_call(r);
#endif
    switch (r[8]) {
#if defined(PLAN) && !defined(SESSION)
#ifdef LINXNU_DESKTOP
    case 48: case 78: case 79: case 291: case 439: return metadata(r);
    case 46: case 279: return dispatch(r, valid, receive, send_bytes);
#endif
    case 134:
#if defined(LINXNU_WINIT) || defined(LINXNU_QT)
        if (r[0] == 7) return guest_bus_action(ram_call, valid, (word)code_begin, (word)code_end, r);
#endif
        return pipe_action(r);
    case 261: {
        word limit[2] = {STACK, STACK};
#ifdef LINXNU_DESKTOP
        if (!r[0] && r[1] == 7) {
            limit[0] = limit[1] = 256;
            if (r[2]) {
                if (!valid(r[2], sizeof limit, 0)) return -14;
                if (memcmp((void *)r[2], limit, sizeof limit)) return -1;
            }
        } else
#endif
        if (r[0] || r[1] != 3 || r[2]) return -38;
        if (r[3]) {
            if (!valid(r[3], sizeof limit, 1)) return -14;
            memcpy((void *)r[3], limit, sizeof limit);
        }
        return 0;
    }
#endif
    case 17: case 23: case 24: case 25: case 29: case 35: case 56: case 57:
    case 61: case 62: case 63: case 64: case 67: case 73: case 80: case 96: case 113: case 160:
    case 172: case 173: case 174: case 175: case 176: case 177: case 178:
        return dispatch(r, valid, receive, send_bytes);
    case 65: case 66: return vectors(r);
    case 214: case 215: case 216: case 222: case 226: case 233: return memory(r);
    default: return -38;
    }
}

#ifdef SESSION
extern unsigned char distro_context[] __asm__("_distro_context");

static word *session_stack(void) {
    const struct launch *launch = session_args();
    unsigned char *cursor = stack + STACK - 16;
    arc4random_buf(cursor, 16);
    const word random_bytes = (word)cursor;
    cursor -= launch->used;
    memcpy(cursor, launch->data, launch->used);
    static const char *const settings[] = {
        "GDK_BACKEND=wayland", "GDK_DISABLE=gl-api:glx:vulkan:dmabuf", "GSK_RENDERER=gl",
        "GDK_GL_DISABLE=base-instance:buffer-storage:external-objects:blend-func-extended:debug"
    };
    enum { GRAPHICS_SETTINGS = sizeof settings / sizeof *settings };
    word info[SESSION_ARGS + 3 + GRAPHICS_SETTINGS];
    unsigned used = 0;
    info[used++] = launch->argc;
    for (unsigned i = 0; i < launch->argc; ++i)
        info[used++] = (word)cursor + launch->offsets[i];
    info[used++] = 0;
    word base = (word)cursor;
    unsigned preset = 0;
#if defined(LINXNU_CLIENT_EGL) && defined(LINXNU_DESKTOP_COMMANDS)
    if (gtk_active) preset = GRAPHICS_SETTINGS;
#endif
    for (unsigned i = 0; i < preset; ++i) {
        size_t length = strlen(settings[i]) + 1;
        cursor -= length;
        memcpy(cursor, settings[i], length);
        info[used++] = (word)cursor;
    }
    for (unsigned i = 0; i < launch->envc; ++i) {
        word value = base + launch->offsets[launch->argc + i];
        unsigned j = 0;
        while (j < preset && strncmp((const char *)value, settings[j], strcspn(settings[j], "=") + 1)) ++j;
        if (j == preset) info[used++] = value;
    }
    info[used++] = 0;
#ifdef BUNDLE
    const unsigned char *program = (const unsigned char *)images[0].text;
    word entry = images[0].text + active->entry;
#else
    const unsigned char *program = ash_text;
    word entry = (word)distro_entry;
#endif
    const word aux[] = {
        3, (word)program + 64, 4, 56, 5, program[56], 6, PAGE,
        7, (word)distro_ld, 9, entry,
#ifdef LINXNU_DESKTOP_COMMANDS
        11, linux_owner[0], 12, linux_owner[0], 13, linux_owner[1], 14, linux_owner[1],
        16, 3, 17, 100, 23, 0, 25, random_bytes,
#else
        11, 0, 12, 0, 13, 0, 14, 0, 16, 3, 17, 100, 23, 0, 25, random_bytes,
#endif
        31, info[1], 0, 0
    };
    word *sp = (word *)(((word)cursor - used * sizeof(word) - sizeof aux) & ~15ul);
    memcpy(sp, info, used * sizeof(word));
    memcpy(sp + used, aux, sizeof aux);
    return sp;
}

static int run_processes(int channel) {
#if (defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)) && defined(LINXNU_DESKTOP_COMMANDS)
    if (!command_resumed && session_begin(channel, session_mode, valid, command_services)) return 125;
#else
    if (session_begin(channel, session_mode, valid, command_services)) return 125;
#endif
#ifdef LINXNU_DESKTOP_COMMANDS
    if (read_owner()) return 125;
#endif
#ifdef BUNDLE
    unsigned char *initial[MAX_IMAGES] = {0};
    for (size_t i = 0; i < sizeof egl_slots / sizeof egl_slots[0]; ++i) egl_slots[i] = reject_graphics;
#endif
#if defined(LINXNU_CLIENT_EGL) && defined(LINXNU_DESKTOP_COMMANDS) && defined(__APPLE__)
    pid_t initial_pid = getpid();
#endif
#ifndef BUNDLE
    size_t bytes = (word)ash_data_end - (word)ash_data;
    unsigned char *original = malloc(bytes);
    if (!original) return 125;
    memcpy(original, ash_data, bytes);
#endif
    for (;;) {
#ifdef BUNDLE
        if (!select_program(session_args()->program) || program_data(initial, 0)) return 125;
        if (bundle_egl[session_args()->program]) {
#if defined(LINXNU_CLIENT_EGL) && defined(LINXNU_DESKTOP_COMMANDS)
#ifdef __APPLE__
            if (getpid() != initial_pid) return session_reexec(command_requests, broker_pid, command_services);
#endif
            session_graphics = bundle_egl[session_args()->program];
            gtk_active = session_graphics == 3;
            if (!(command_services & SESSION_WAYLAND) || !desktop_egl_start()) return 126;
#else
            return 126;
#endif
        }
#endif
#ifdef LINXNU_DESKTOP_COMMANDS
        desktop_command_requests(command_requests, broker_pid, command_services);
#ifdef LINXNU_SPAWN
        session_worker_services(command_requests, broker_pid, command_services);
#endif
#endif
#ifdef LINXNU_THREADS
        long status = thread_run(session_stack(), valid, ash_syscall, 0, NULL);
#else
        long status = enter_ash(session_stack());
#endif
#ifdef LINXNU_VIM
        lx_vim_delete_timer();
#endif
#ifdef LINXNU_DESKTOP_COMMANDS
        if (status != LONG_MIN) session_spawn_exit(status);
#ifdef LINXNU_CLIENT_EGL
        if (session_graphics && (!desktop_egl_stop() || status == LONG_MIN)) return 126;
        if (gtk_active) fprintf(stderr, "GTK GLES completed %.79s\n", module_path(0));
#endif
        if (command_events) desktop_events_reset();
        command_events = 0;
#endif
#ifdef BUNDLE
        if (!glibc_complete()) return 125;
        glibc_fini();
#endif
        if (distro_relro != 3) return 125;
        if (status != LONG_MIN) return (int)(status & 255);
#ifdef BUNDLE
        if (program_data(initial, 1)) return 125;
#else
        if (mprotect(ash_data, bytes, PROT_READ | PROT_WRITE)) return 125;
        memcpy(ash_data, original, bytes);
#endif
        memset(distro_context, 0, 16);
        distro_relro = 0;
        memory_reset();
        if (mmap(stack, STACK, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE | MAP_FIXED, -1, 0) != stack)
            return 125;
    }
}
#endif

#if defined(LINXNU_DESKTOP) && !defined(LINXNU_UI_ROOT)
static const char *ram_file;

static int supply_file(syscall_fn call) {
    ram_call = call;
#ifdef LINXNU_BUS
    if (bus_files(call, requested_owner[0], requested_owner[1])) return -1;
#endif
    const char *dirs[] = {"/usr", "/usr/bin", "/usr/lib", "/tmp",
#ifdef LINXNU_WINIT
                          "/run", "/run/icons",
#endif
    };
    for (size_t i = 0; i < sizeof dirs / sizeof *dirs; ++i) {
        long args[6] = {-100, (long)dirs[i], 0755};
        long rc = call(34, args);
        if (rc && rc != -17) return -1;
    }
#ifdef LINXNU_WINIT
    if (session_cursors(call)) return -1;
#endif
    if (!ram_file) return 0;
    long open_args[6] = {-100, (long)ram_file, 0301, 0600};
#ifdef LINXNU_BUS
    if (requested_owner[0]) open_args[3] = 0444;
#endif
    long fd = call(56, open_args);
    if (fd < 0) return -1;
    unsigned char buf[4096];
    size_t total = 0;
    int status = -1;
    for (;;) {
        size_t size = fread(buf, 1, sizeof buf, stdin);
        if (!size) {
            if (feof(stdin) && !ferror(stdin)) status = 0;
            break;
        }
        total += size;
        long args[6] = {fd, (long)buf, (long)size};
        if (total > 1 << 20 || call(64, args) != (long)size) break;
    }
    long close_args[6] = {fd};
    return call(57, close_args) ? -1 : status;
}
#endif

static int execute(linux_uname_fn identity, service_fn service, syscall_fn linux_call) {
    (void)linux_call;
    (void)identity;
    dispatch = service;
#ifdef LINXNU_UI_ROOT
    ram_call = linux_call;
#elif defined(LINXNU_DESKTOP)
    if (supply_file(linux_call)) return 1;
#ifdef LINXNU_BUS
    if (requested_owner[0] && bus_owner(linux_call, requested_owner[0], requested_owner[1])) return 1;
#endif
#if defined(LINXNU_WINIT) || defined(LINXNU_QT)
    if (desktop_assets(linux_call)) return 1;
#endif
#endif
#ifdef LINXNU_DESKTOP
    if (read_owner()) return 1;
#endif
#ifdef SESSION
    struct timespec wall;
    long set_time[6] = {0, (long)&wall};
    if (clock_gettime(CLOCK_REALTIME, &wall) || linux_call(112, set_time)) return 1;
#ifdef LINXNU_SESSION_RW
    int control = preflight[DESKTOP_PEERS];
    if (control >= 0) {
        int accepted = !session_server(linux_call, run_processes, preflight);
        preflight[DESKTOP_PEERS] = -1;
        if (!accepted || session_approve_mount(control)) {
            close(control);
            return 1;
        }
        fputs("PASS Linux read-only preflight complete\n", stderr);
        return 0;
    }
#endif
    exit_status = session_server(linux_call, run_processes, service_channels);
    return exit_status < 0;
#else
    unsigned char *top = stack + STACK;
#ifdef GLIBC
    word *sp = glibc_stack(top);
#else
    const char *strings[] = {"/bin/sh", interactive ? "-i" : "-s", "HOME=/", "PATH=/bin", "PS1=linxnu> "};
    word address[5];
    unsigned char *cursor = top - 16;
    for (size_t i = 0; i < sizeof strings / sizeof *strings; ++i) {
        size_t n = strlen(strings[i]) + 1;
        cursor -= n;
        memcpy(cursor, strings[i], n);
        address[i] = (word)cursor;
    }
    arc4random_buf(top - 16, 16);
    const word initial[] = {
        2, address[0], address[1], 0, address[2], address[3], address[4], 0,
        3, (word)ash_text + 64, 4, 56, 5, ash_text[56], 6, PAGE,
#ifdef DISTRO
        7, (word)distro_ld, 9, (word)distro_entry,
#else
        9, (word)ash_start,
#endif
        11, 0, 12, 0, 13, 0, 14, 0, 16, 3, 17, 100, 23, 0, 25, (word)top - 16,
        31, address[0], 0, 0
    };
    word *sp = (word *)(((word)cursor - sizeof initial) & ~15ul);
    memcpy(sp, initial, sizeof initial);
#endif
    if (interactive)
        fputs("Files stay in Linux RAM until you type exit. Only shell builtins are available.\n", stderr);
#ifdef LINXNU_THREADS
#ifdef LINXNU_DESKTOP
    if (!desktop_events_start()) return 1;
#if defined(LINXNU_BUS) || defined(LINXNU_QT)
    if (bus_fd >= 0 && !desktop_bus_import(bus_fd, bus_pid)) {
        desktop_events_reset();
        return 1;
    }
#endif
#ifdef LINXNU_BUS
    if (bus_control >= 0 && !bus_start(bus_control)) {
        desktop_events_reset();
        return 1;
    }
#endif
#ifdef LINXNU_QT
    for (int i = 0; i < STREAM_COUNT; ++i) {
        if (qt_streams[i] >= 0 && !desktop_import(i, qt_streams[i])) {
            desktop_events_reset();
            return 1;
        }
    }
    if (desktop_wayland_attach(STDIN_FILENO, STDOUT_FILENO) != 64) {
        desktop_events_reset();
        return 1;
    }
#ifdef LINXNU_QT_EGL
    if (!desktop_egl_start()) {
        desktop_events_reset();
        return 1;
    }
#endif
#endif
#ifdef LINXNU_WINIT
    if (!desktop_winit_start()) {
        desktop_events_reset();
        return 1;
    }
#endif
#ifdef LINXNU_DISPLAY_FIXTURE
    int test_display = glibc_argc == 2 && !strcmp(glibc_argv[1], "display");
    int test_listener = glibc_argc == 2 && !strcmp(glibc_argv[1], "listener");
    if ((test_display && !start_server()) || (test_listener && !start_client())) {
        desktop_events_reset();
        return 1;
    }
#endif
#endif
    exit_status = (int)(thread_run(sp, valid, ash_syscall, 0, NULL) & 255);
#ifdef LINXNU_DESKTOP
#ifdef LINXNU_BUS
    if (bus_control >= 0) bus_stop();
#endif
#ifdef LINXNU_DISPLAY_FIXTURE
    if (test_display && !stop_server() && !exit_status) exit_status = 126;
    if (test_listener && !stop_client() && !exit_status) exit_status = 126;
#endif
#ifdef LINXNU_WINIT
    if (!desktop_winit_stop() && !exit_status) exit_status = 126;
#endif
#ifdef LINXNU_QT_EGL
    if (!desktop_egl_stop() && !exit_status) exit_status = 126;
#endif
    desktop_events_reset();
#endif
#else
    exit_status = (int)(enter_ash(sp) & 255);
#endif
    return 0;
#endif
}

#ifdef LINXNU_BUS
static int bus_execute(linux_uname_fn identity, service_fn service, syscall_fn call) {
    int result = execute(identity, service, call);
    if (requested_owner[0] && bus_owner(call, 0, 0)) return 1;
    return result;
}
#endif

#ifdef LINXNU_UI_ROOT
int desktop_binding(size_t count, size_t index, const char *path, size_t length) {
    if (count != active_count || index >= count) return -1;
    const struct image_spec *spec = images[index].spec;
    const char *name = strrchr(path, '/');
    if (!name || strcmp(name + 1, spec->name) || spec->size != length) return -1;
    if (!index) return strcmp(path, glibc_program);
    return index >= glibc_initial ? strcmp(path, glibc_paths[index]) : 0;
}

int desktop_root(linux_uname_fn, service_fn, syscall_fn, exercise_fn);
int desktop_prepare(syscall_fn);

static int run_mounted(linux_uname_fn identity, service_fn service, syscall_fn call) {
    int result = execute(identity, service, call);
    for (word fd = 0; fd < 64; ++fd) {
        word request[9] = {fd, [8] = 57};
        long rc = service(request, valid, NULL, NULL);
        if (rc && rc != -9) result = -1;
    }
    return result;
}

static int mounted(linux_uname_fn identity, service_fn service, syscall_fn call) {
    return desktop_root(identity, service, call, run_mounted);
}
#endif

static unsigned long long epoch;

static unsigned long long host_ns(clockid_t id) {
    struct timespec t;
    if (clock_gettime(id, &t)) abort();
    return 1000000000ull * t.tv_sec + t.tv_nsec;
}

static unsigned long long now(void) {
    return epoch + host_ns(CLOCK_MONOTONIC);
}

static char log_buffer[16384];
static size_t used;

static void log_message(const char *p, int n) {
    if (n > 0 && (size_t)n <= sizeof log_buffer - used) {
        memcpy(log_buffer + used, p, n);
        used += n;
    }
}

#ifdef LINXNU_WINDOW
int desktop_linux_main(int argc, char **argv) {
#else
int main(int argc, char **argv) {
#endif
#if defined(BUNDLE) && defined(LINXNU_DESKTOP_COMMANDS)
    int libraries = argc == 2 && !strcmp(argv[1], "--list-command-libraries");
    int graphics = argc == 2 && !strcmp(argv[1], "--list-command-graphics");
    if (graphics || libraries || (argc == 2 && !strcmp(argv[1], "--list-commands"))) {
        if (!bundle_count || bundle_count > BUNDLE_LIMIT || glibc_count > BUNDLE_LIMIT ||
            bundle_extra_count > BUNDLE_LIMIT) return 125;
        for (slot i = 0; i < bundle_count; ++i) {
#ifndef LINXNU_CLIENT_EGL
            if (bundle_egl[i]) continue;
#endif
            const struct program *program = &bundle_programs[i];
            slot app = program->objects[0];
            if (!program->count || program->count > BUNDLE_LIMIT || app >= glibc_count ||
                fputs(bundle_files[app].path, stdout) == EOF) return 125;
            if (graphics) {
                static const char *const backends[] = {"default", "EGL", "Vulkan", "GTK GLES"};
                unsigned index = bundle_egl[i];
                if (index >= sizeof backends / sizeof *backends || printf("\t%s", backends[index]) < 0) return 125;
            }
            if (libraries) {
                for (slot j = 1; j < program->count; ++j) {
                    slot index = program->objects[j];
                    if (index >= glibc_count || printf("\t%.64s", glibc_layout[index].name) < 0) return 125;
                }
            }
            if (putchar('\n') == EOF) return 125;
        }
        for (slot i = 0; i < bundle_extra_count; ++i) {
            const struct dependency *item = &bundle_extras[i];
            if (item->program != BUNDLE_SCRIPT) continue;
            const char *path = item->file.path;
            if (!memchr(path, 0, sizeof item->file.path) || strncmp(path, "/usr/bin/", 9) || !path[9] ||
                strpbrk(path + 9, "/\t\r\n") || printf("%s%s\n", path, graphics ? "\tdefault" : "") < 0) return 125;
        }
        return fflush(stdout) == EOF ? 125 : 0;
    }
#if defined(__APPLE__) && !defined(LINXNU_CLIENT_EGL)
    if (argc == 2 && !strcmp(argv[1], "--check-metal-buffers")) {
        if (!bundle_count || bundle_count > BUNDLE_LIMIT) return 125;
        for (slot i = 0; i < bundle_count; ++i)
            if (bundle_egl[i]) return 77;
        puts("Wayland commands only");
        return 0;
    }
#endif
#endif
#if defined(__APPLE__) && defined(WAYLAND_EGL) && (defined(LINXNU_CLIENT_EGL) || defined(LINXNU_WINIT))
    if (argc == 2 && !strcmp(argv[1], "--check-metal-buffers")) {
        if (!lx_metal_probe()) return 77;
        puts("Metal buffers ready");
        return 0;
    }
#endif
#if defined(LINXNU_UI_ROOT) || defined(LINXNU_NIRI_ROOT)
    int root_fd = -1;
#endif
#ifdef LINXNU_QT_EGL
    if (argc >= 2 && !strcmp(argv[1], "--pond-sidebar")) {
        qt_sidebar = 1;
        --argc;
        ++argv;
    }
#endif
#ifdef LINXNU_UI_ROOT
    if (argc == 3 && !strcmp(argv[1], "--check-root-fd")) {
        if (getenv("LINXNU_SAMPLE_FD") || getenv("LINXNU_SAMPLE_GPT") || getenv("LINXNU_MEDIA_FD") ||
            getenv("LINXNU_MEDIA_SELECTION") || (root_fd = desktop_channel(argv[2])) < 0 ||
            root_client_start(root_fd) || !glibc_init(1, argv)) return 64;
        int invalid = desktop_prepare(lkl_syscall);
        glibc_fini();
        if (close(root_fd)) invalid = 1;
        return invalid ? 125 : 0;
    }
#endif
#if defined(GLIBC) && !defined(SESSION)
#ifdef LINXNU_DESKTOP
#if defined(LINXNU_BUS) || defined(LINXNU_QT)
    if (argc >= 2 && (!strcmp(argv[1], "--bus-fd") || !strcmp(argv[1], "--user-bus-fd"))) {
        if (argc < 4 || (bus_fd = desktop_channel(argv[2])) < 0 ||
            !*argv[3] || argv[3][strspn(argv[3], "0123456789")]) return 64;
        long pid = strtol(argv[3], NULL, 10);
        if (pid <= 0 || pid > INT_MAX) return 64;
        bus_pid = (int)pid;
        if (!strcmp(argv[1], "--user-bus-fd")) {
#ifdef LINXNU_BUS
            if (strcmp(glibc_program, "/usr/bin/dbus-send") && strcmp(glibc_program, "/usr/bin/gdbus")) return 64;
#endif
            ssize_t n;
            do n = recv(bus_fd, requested_owner, sizeof requested_owner, MSG_DONTWAIT); while (n < 0 && errno == EINTR);
            if (n != sizeof requested_owner || requested_owner[0] < 1 || requested_owner[1] < 1) return 64;
        }
        argc -= 3;
        argv += 3;
    }
#endif
#ifdef LINXNU_BUS
    if (argc >= 2 && !strcmp(argv[1], "--bus-control")) {
        if (argc < 3 || bus_fd >= 0 || (bus_control = desktop_channel(argv[2])) < 0) return 64;
        argc -= 2;
        argv += 2;
    }
    if (argc >= 2 && !strcmp(argv[1], "--session-owner")) {
        if (argc < 5 || bus_control < 0 || strcmp(glibc_program, "/usr/bin/dbus-daemon") ||
            strcmp(argv[4], "--ram-file")) return 64;
        for (int i = 0; i < 2; ++i) {
            const char *value = argv[2 + i];
            if (!*value || value[strspn(value, "0123456789")]) return 64;
            long id = strtol(value, NULL, 10);
            if (id < 1 || id > INT_MAX) return 64;
            requested_owner[i] = (int)id;
        }
        argc -= 3;
        argv += 3;
    }
#endif
#ifdef LINXNU_QT
    if (argc >= 2 && !strcmp(argv[1], "--ipc-fd")) {
        if (argc < 3 || (qt_control = desktop_channel(argv[2])) < 0 || qt_control == bus_fd) return 64;
        argc -= 2;
        argv += 2;
        while (argc >= 2 && (!strcmp(argv[1], "--niri-fd") || !strcmp(argv[1], "--actions-fd") ||
                             !strcmp(argv[1], "--shell-fd") || !strcmp(argv[1], "--apps-fd") ||
                             !strcmp(argv[1], "--files-fd") || !strcmp(argv[1], "--preferences-fd") ||
                             !strcmp(argv[1], "--terminal-fd"))) {
            if (!strcmp(argv[1], "--terminal-fd")) qt_terminal = 1;
            int i = !strcmp(argv[1], "--niri-fd") ? STREAM_NIRI :
                    !strcmp(argv[1], "--actions-fd") ? STREAM_ACTIONS :
                    !strcmp(argv[1], "--files-fd") ? STREAM_FILES :
                    !strcmp(argv[1], "--preferences-fd") ? STREAM_PREFERENCES :
                    !strcmp(argv[1], "--apps-fd") ? STREAM_APPS : STREAM_SHELL;
            int fd = argc < 3 ? -1 : desktop_channel(argv[2]);
            if (fd < 0 || fd == qt_control || fd == bus_fd || qt_streams[i] >= 0) return 64;
            for (int j = 0; j < STREAM_COUNT; ++j) if (qt_streams[j] == fd) return 64;
            qt_streams[i] = fd;
            argc -= 2;
            argv += 2;
        }
        if (qt_streams[STREAM_ACTIONS] >= 0 && qt_streams[STREAM_NIRI] < 0) return 64;
#if !defined(LINXNU_POND) || !defined(LINXNU_QT_ROOT) || !defined(LINXNU_QT_EGL)
        if (qt_streams[STREAM_PREFERENCES] >= 0 || qt_streams[STREAM_FILES] >= 0) return 64;
#endif
    }
#ifdef LINXNU_QT_EGL
    if (qt_sidebar && qt_streams[STREAM_ACTIONS] < 0) return 64;
#endif
#endif
#ifdef LINXNU_WINIT
#ifdef LINXNU_WINIT_ROOT
    int controller = -1;
#endif
    if (argc >= 2 && !strcmp(argv[1], "--refresh-hz")) {
        if (argc < 3 || !desktop_winit_refresh(argv[2])) return 64;
        argc -= 2;
        argv += 2;
    }
    if (argc >= 2 && (!strcmp(argv[1], "--control-fd") || !strcmp(argv[1], "--client-fd") ||
                      !strcmp(argv[1], "--session-fd"))) {
        int mode = !strcmp(argv[1], "--session-fd") ? DESKTOP_SESSION :
                   !strcmp(argv[1], "--client-fd") ? DESKTOP_CLIENT : DESKTOP_CONTROLLER;
        if (argc < 3 || !desktop_winit_control(argv[2], mode)) return 64;
#ifdef LINXNU_WINIT_ROOT
        controller = desktop_channel(argv[2]);
#endif
        argc -= 2;
        argv += 2;
    }
#endif
#ifdef LINXNU_UI_ROOT
    if (argc >= 2 && !strcmp(argv[1], "--root-fd")) {
        if (argc < 3 || getenv("LINXNU_SAMPLE_FD") || getenv("LINXNU_SAMPLE_GPT") ||
            (root_fd = desktop_channel(argv[2])) < 0) return 64;
#ifdef LINXNU_WINIT_ROOT
        if (controller < 0 || root_fd == controller) return 64;
#else
        if (qt_control < 0 || root_fd == qt_control || root_fd == bus_fd) return 64;
        for (int i = 0; i < STREAM_COUNT; ++i) if (root_fd == qt_streams[i]) return 64;
#endif
        if (root_client_start(root_fd)) return 64;
        argc -= 2;
        argv += 2;
    }
#endif
#ifdef LINXNU_WINIT_ROOT
    if (argc != 3 || strcmp(argv[1], "--config") ||
        (strcmp(argv[2], "config.kdl") && (root_fd < 0 || strcmp(argv[2], SESSION_POND_CONFIG)))) return 64;
#elif defined(LINXNU_QT_ROOT)
    if (argc != 2 || strcmp(argv[1], "--no-color")) return 64;
#if defined(LINXNU_POND) && defined(LINXNU_QT_EGL)
    if ((qt_streams[STREAM_PREFERENCES] >= 0 || qt_streams[STREAM_FILES] >= 0) &&
        (!qt_sidebar || root_fd < 0)) return 64;
#endif
#else
    if (argc >= 2 && !strcmp(argv[1], "--ram-file")) {
        if (argc < 4 || strcmp(argv[3], "--")) return 64;
        ram_file = argv[2];
        size_t n = strlen(ram_file);
        if (!n || n > 127 || !strcmp(ram_file, ".") || !strcmp(ram_file, "..") ||
            strspn(ram_file, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._") != n)
            return 64;
        argc -= 3;
        argv += 3;
    }
#endif
#endif
    if (!glibc_init(argc, argv)) return 64;
#ifdef LINXNU_TRACE_FAULT
    if (!fault_start()) return 125;
#endif
#elif defined(SESSION)
#ifdef LINXNU_NIRI_ROOT
    static int channels[DESKTOP_PEERS];
#ifdef LINXNU_DESKTOP_COMMANDS
#if defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)
    if (!session_executable()) return 125;
#endif
    if (argc == 6 && (!strcmp(argv[3], "--bus-requests") || !strcmp(argv[3], "--desktop-requests") ||
                      !strcmp(argv[3], "--network-requests")) &&
        (!strcmp(argv[1], "--command-fd") || !strcmp(argv[1], "--command-pty"))) {
        if ((command_requests = desktop_socket(argv[4], SOCK_DGRAM)) < 0 ||
            !*argv[5] || argv[5][strspn(argv[5], "0123456789")]) return 64;
        long pid = strtol(argv[5], NULL, 10);
        if (pid <= 0 || pid > INT_MAX) return 64;
        broker_pid = (int)pid;
        command_services = SESSION_BUS;
        if (strcmp(argv[3], "--bus-requests")) command_services |= SESSION_NIRI | SESSION_WAYLAND;
        if (!strcmp(argv[3], "--network-requests")) command_services |= SESSION_TCP;
        argc -= 3;
    }
#endif
#ifdef LINXNU_SESSION_USER
#ifdef LINXNU_PERSISTENCE
#ifdef LINXNU_SESSION_RW
    if (argc != 6 + 2 * DESKTOP_PEERS || strcmp(argv[1], "--mount-session")) return 64;
    for (int i = 0; i <= DESKTOP_PEERS; ++i) {
        preflight[i] = desktop_channel(argv[i + 2]);
        if (preflight[i] < 0) return 64;
        for (int j = 0; j < i; ++j) if (preflight[i] == preflight[j]) return 64;
    }
    argc -= DESKTOP_PEERS + 2;
    argv += DESKTOP_PEERS + 2;
#endif
    if (argc != 4 + DESKTOP_PEERS || strcmp(argv[1], "--root-service") ||
        strcmp(argv[argc - 2], "--user")) return 64;
#ifdef LINXNU_MEDIA_WRITE
    const char *access_mode = getenv("LINXNU_MEDIA_ACCESS");
    if (!access_mode || strcmp(access_mode, "read-write")) return 64;
#elif defined(LINXNU_TEST_HOME)
    if (strcmp(argv[argc - 1], "linxnu")) return 64;
#endif
#endif
    if (argc == 4 + DESKTOP_PEERS && !strcmp(argv[1], "--root-service") &&
        !strcmp(argv[argc - 2], "--user")) {
#ifdef LINXNU_MEDIA_READER
        if (!getenv("LINXNU_MEDIA_FD") || !getenv("LINXNU_MEDIA_SELECTION") || getenv("LINXNU_DURABILITY") ||
            getenv("LINXNU_SAMPLE_FD") || getenv("LINXNU_SAMPLE_GPT")) return 64;
#else
        if (!getenv("LINXNU_SAMPLE_FD") || getenv("LINXNU_SAMPLE_GPT") ||
            getenv("LINXNU_MEDIA_FD") || getenv("LINXNU_MEDIA_SELECTION")) return 64;
#endif
        if (session_user(argv[argc - 1])) return 64;
        argc -= 2;
    }
#endif
    if (argc == 2 + DESKTOP_PEERS && !strcmp(argv[1], "--root-service")) {
        for (int i = 0; i < DESKTOP_PEERS; ++i) {
            channels[i] = desktop_channel(argv[i + 2]);
            if (channels[i] < 0) return 64;
            for (int j = 0; j < i; ++j) if (channels[i] == channels[j]) return 64;
#ifdef LINXNU_SESSION_RW
            for (int j = 0; j <= DESKTOP_PEERS; ++j) if (channels[i] == preflight[j]) return 64;
#endif
        }
        service_channels = channels;
        argc = 1;
#ifdef LINXNU_SPAWN
    } else if (argc == 3 && !strcmp(argv[1], "--spawn-client")) {
        if (getenv("LINXNU_SAMPLE_FD") || getenv("LINXNU_SAMPLE_GPT")) return 64;
        int input = desktop_channel(argv[2]);
        root_fd = session_accept_worker(input, valid, &command_requests, &broker_pid, &command_services);
        if (root_fd < 0) return 64;
        command_resumed = 1;
#endif
#if defined(LINXNU_CLIENT_EGL) && defined(LINXNU_DESKTOP_COMMANDS)
    } else if (argc == 4 && !strcmp(argv[1], "--resume-client")) {
        if (getenv("LINXNU_SAMPLE_FD") || getenv("LINXNU_SAMPLE_GPT")) return 64;
        int input = desktop_channel(argv[2]), output = desktop_channel(argv[3]);
        root_fd = session_resume(input, output, valid, &command_requests, &broker_pid, &command_services);
        if (root_fd < 0) return 64;
        command_resumed = 1;
#endif
    } else if (argc == 3 && (!strcmp(argv[1], "--command-fd") || !strcmp(argv[1], "--command-pty"))) {
        if (getenv("LINXNU_SAMPLE_FD") || getenv("LINXNU_SAMPLE_GPT") ||
            (root_fd = desktop_channel(argv[2])) < 0) return 64;
        session_mode = !strcmp(argv[1], "--command-pty") ? SESSION_TERMINAL : SESSION_STREAM;
    } else
#endif
    {
        if (argc > 2 || (argc == 2 && strcmp(argv[1], "--console") &&
                         strcmp(argv[1], "--command-stream"))) return 64;
        if (argc == 2 && !strcmp(argv[1], "--command-stream")) session_mode = SESSION_STREAM;
        else session_mode = argc == 2 || isatty(STDIN_FILENO) ? SESSION_CONSOLE : SESSION_SCRIPT;
    }
#if defined(LINXNU_PERSISTENCE) || defined(LINXNU_DIRECT_TEST) || defined(LINXNU_MEDIA_READER)
    if (!service_channels) return 64;
#endif
#ifdef LINXNU_SESSION_RW
    if (session_mount_signals()) return 125;
#endif
#ifdef LINXNU_NIRI_ROOT
    if (session_mode == SESSION_TERMINAL && !private_terminal()) return 64;
#endif
#else
    if (argc > 2 || (argc == 2 && strcmp(argv[1], "--console"))) {
        fputs("Usage: native-shell [--console]\n", stderr);
        return 64;
    }
    interactive = argc == 2 || isatty(STDIN_FILENO);
#endif
    size_t size = 96ul << 20;
    void *arena = NULL;
    size_t total = STACK + 3 * PAGE;
    void *mapping = mmap(NULL, total, PROT_NONE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (mapping == MAP_FAILED) return 125;
    stack = (unsigned char *)(((word)mapping + 2 * PAGE - 1) & ~(word)(PAGE - 1));
    if (mprotect(stack, STACK, PROT_READ | PROT_WRITE)) return 125;
    int failed = 0;
#if defined(LINXNU_UI_ROOT) || defined(LINXNU_NIRI_ROOT)
    if (root_fd >= 0) {
#ifdef LINXNU_UI_ROOT
        failed = desktop_prepare(lkl_syscall) || run_mounted(NULL, shell_call, lkl_syscall);
#else
        exit_status = run_processes(root_fd);
#endif
        close(root_fd);
    } else
#endif
    {
        arena = calloc(1, size);
        if (!arena) return 125;
#ifdef SESSION
        epoch = host_ns(CLOCK_REALTIME) - host_ns(CLOCK_MONOTONIC);
#endif
#ifdef LINXNU_UI_ROOT
        failed = linxnu_run(arena, size, log_message, now, mounted) <= 0;
#elif defined(LINXNU_BUS)
        failed = linxnu_run(arena, size, log_message, now, bus_execute) <= 0;
#else
        failed = linxnu_run(arena, size, log_message, now, execute) <= 0;
#endif
    }
#ifdef LINXNU_MODULES
    glibc_fini();
#endif
    memory_reset();
    munmap(mapping, total);
    free(arena);
    if (failed) {
        fwrite(log_buffer, 1, used, stderr);
        return 125;
    }
#if defined(GLIBC) && !defined(SESSION)
    if (!glibc_complete()) return 125;
#elif defined(DISTRO) && !defined(SESSION)
    if (distro_relro != 3) return 125;
#endif
    return exit_status;
}
