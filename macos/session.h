#pragma once

#include "port.h"
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>

enum {
    SESSION_MAX = 256, SESSION_IO = 32768, SESSION_PATH = 4096, SESSION_FLOCK = 32,
    SESSION_PEERS = 64, SESSION_ARGS = 512, SESSION_BYTES = 131072, DESKTOP_PEERS = 3,
    SESSION_DIGEST = 0x10000, SESSION_PART = 65536, SESSION_HASH = 32, SESSION_FILE = 32 << 20
};
typedef unsigned long slot;
enum { SESSION_NAME = 32, SESSION_HOME = sizeof "/home/" + SESSION_NAME, SESSION_ACCOUNT = 0x10001,
       SESSION_CHECK_COMMAND = 0x10002, SESSION_WAL_REGION = 0x10003, SESSION_POND_NIRI = 0x10004 };
#define SESSION_POND_CONFIG "/run/linxnu-niri.kdl"
enum { SESSION_WAL_BYTES = 32768, SESSION_WAL_REGIONS = 32, SESSION_WAL_MAP = 0x10000001 };
struct session_profile {
    char home[sizeof "HOME=/home/" + SESSION_NAME], user[sizeof "USER=" + SESSION_NAME];
    char login[sizeof "LOGNAME=" + SESSION_NAME], runtime[64];
};
static inline int session_name(const char *name) {
    const char *letters = "abcdefghijklmnopqrstuvwxyz_";
    return *name && strchr(letters, *name) && strlen(name) <= SESSION_NAME &&
           strspn(name, "abcdefghijklmnopqrstuvwxyz_0123456789-") == strlen(name);
}
#ifdef LINXNU_ROOT
struct session_account {
    const char *name;
    char home[SESSION_HOME];
    char nodename[65];
    long uid, gid;
};

static inline int session_account_name(struct session_account *account, const char *name) {
    if (!session_name(name) || !strcmp(name, "root")) return -1;
    account->name = name;
    memcpy(account->home, "/home/", 6);
    memcpy(account->home + 6, name, strlen(name) + 1);
    return 0;
}

static inline long session_account_id(const char *s) {
    if (!*s || (s[0] == '0' && s[1]) || strlen(s) > 10 || s[strspn(s, "0123456789")]) return -1;
    long id = strtol(s, NULL, 10);
    return id >= UINT32_MAX ? -1 : id;
}

static inline int session_login_shell(const char *path) {
    if (!strncmp(path, "/usr/", 5)) path += 4;
    return !strcmp(path, "/bin/bash") || !strcmp(path, "/bin/fish") || !strcmp(path, "/bin/zsh") ||
           !strcmp(path, "/bin/sh") || !strcmp(path, "/bin/dash");
}

static inline int session_account_records(struct session_account *account, char *data) {
    enum { FIRST = 1000, LAST = 60000 };
    unsigned char seen[(LAST + 8) / 8] = {0};
    while (*data) {
        char *line = strsep(&data, "\n");
        if (!data || !*line) return -1;
        char *fields[7];
        for (unsigned i = 0; i < 7; ++i) {
            fields[i] = strsep(&line, ":");
            if (!fields[i]) return -1;
        }
        if (line || !*fields[0]) return -1;
        long uid = session_account_id(fields[2]), gid = session_account_id(fields[3]);
        if (uid < 0 || gid < 0) return -1;
        int selected = !strcmp(fields[0], account->name);
        if (uid >= FIRST && uid <= LAST) {
            unsigned bit = 1u << (uid % 8);
            if ((seen[uid / 8] & bit) && (selected || uid == account->uid)) return -1;
            seen[uid / 8] |= bit;
        }
        if (!selected) continue;
        if (account->uid || uid < FIRST || uid > LAST || !gid || gid > LAST ||
            strcmp(fields[5], account->home) || !session_login_shell(fields[6])) return -1;
        account->uid = uid;
        account->gid = gid;
    }
    return account->uid ? 0 : -1;
}

static inline int session_read_account(syscall_fn invoke, long root, struct session_account *account) {
    enum { NONBLOCK = 04000, NO_XDEV = 1, NO_SYMLINKS = 4, IN_ROOT = 16, OPENAT2 = 437, FSTAT = 80,
           PREAD = 67, CLOSE = 57 };
    long how[3] = {NONBLOCK, 0, IN_ROOT | NO_XDEV | NO_SYMLINKS};
    long args[6] = {root, (long)"etc/passwd", (long)how, sizeof how};
    long fd = invoke(OPENAT2, args);
    if (fd < 0) return -1;
    slot info[16] = {0};
    long stat_args[6] = {fd, (long)info}, close_args[6] = {fd};
    long size = invoke(FSTAT, stat_args) || (info[2] & 0170000) != 0100000 ? -1 : (long)info[6];
    char *data = size > 0 && size <= (1 << 20) ? malloc(size + 1) : NULL;
    long read_args[6] = {fd, (long)data, size};
    int status = -1;
    if (data && invoke(PREAD, read_args) == size && !memchr(data, 0, size)) {
        data[size] = 0;
        status = session_account_records(account, data);
    }
    free(data);
    return invoke(CLOSE, close_args) || status;
}

static inline int session_identity(syscall_fn invoke, long uid, long gid) {
    enum { GETGROUPS = 158, GETUID = 174, GETEUID = 175, GETGID = 176, GETEGID = 177 };
    long args[6] = {0};
    return invoke(GETGROUPS, args) || invoke(GETUID, args) != uid || invoke(GETEUID, args) != uid ||
           invoke(GETGID, args) != gid || invoke(GETEGID, args) != gid;
}

static inline int session_as_user(syscall_fn invoke, const struct session_account *account) {
    enum { SETGROUPS = 159, SETRESUID = 147, SETRESGID = 149 };
    long groups[6] = {0}, gid[6] = {account->gid, account->gid}, uid[6] = {account->uid, account->uid};
    return invoke(SETGROUPS, groups) || invoke(SETRESGID, gid) || invoke(SETRESUID, uid) ||
           session_identity(invoke, account->uid, account->gid);
}

static inline int session_as_root(syscall_fn invoke) {
    enum { SETRESUID = 147, SETRESGID = 149 };
    long args[6] = {0};
    return invoke(SETRESUID, args) || invoke(SETRESGID, args) || session_identity(invoke, 0, 0);
}
#endif
#if defined(LINXNU_NIRI_ROOT) && !defined(LINXNU_ATTACHED_TEST) && !defined(LINXNU_DIRECT_TEST) && \
    (defined(LINXNU_SESSION_CONFIG) || (!defined(LINXNU_MEDIA_READER) && \
     (defined(LINXNU_DESKTOP_COMMANDS) || defined(LINXNU_PERSISTENCE))))
#define LINXNU_SESSION_USER
int session_user(const char *);
#if defined(LINXNU_PERSISTENCE) && defined(LINXNU_SESSION_CONFIG)
#define LINXNU_SESSION_RW
int session_mount_signals(void);
int session_approve_mount(int);
#elif defined(LINXNU_PERSISTENCE)
#define LINXNU_TEST_HOME
#endif
#endif
static inline slot session_hash_bytes(slot length) {
    if (!length || length > SESSION_FILE) return 0;
    return ((length + SESSION_PART - 1) / SESSION_PART) * SESSION_HASH;
}
#define SESSION_NIRI_ICONS "/run/icons/niri"
#define SESSION_ICON_SEARCH "XCURSOR_PATH=~/.local/share/icons:~/.icons:/usr/local/share/icons:/usr/share/icons:" \
                            "/usr/share/pixmaps:~/.cursors:/usr/share/cursors/xorg-x11:"
#define SESSION_CURSOR_PATH SESSION_ICON_SEARCH "/run/icons"
enum session_io { SESSION_SCRIPT, SESSION_CONSOLE, SESSION_STREAM, SESSION_TERMINAL };
enum { SESSION_BUS = 1, SESSION_NIRI = 2, SESSION_WAYLAND = 4, SESSION_PTY_CHILD = 8, SESSION_TCP = 16,
       SESSION_AUDIO = 128, SESSION_DOCUMENT = 256 };
struct reply { long result; slot size; };
union ancillary { struct cmsghdr align; unsigned char bytes[CMSG_SPACE(sizeof(int))]; };
struct packet {
    slot nr, arg[5], size;
    unsigned char bytes[SESSION_IO];
};
#define SESSION_PYTHON "/usr/bin/python3.14"
#define SESSION_PYDOC "/usr/bin/pydoc3.14"
struct script_command {
    char interpreter[sizeof SESSION_PYTHON], argument[16], path[80];
};
static inline const char *session_python_alias(const struct script_command *command) {
    const char *path = command->interpreter, *arg = command->argument;
    if (!strcmp(path, "/usr/bin/env")) {
        if (!strcmp(arg, "python")) return "/usr/bin/python";
        if (!strcmp(arg, "python3")) return "/usr/bin/python3";
    } else if (!*arg && (!strcmp(path, "/usr/bin/python") || !strcmp(path, "/usr/bin/python3"))) return path;
    return NULL;
}
static inline int session_script_header(const unsigned char *bytes, size_t size, struct script_command *command) {
    if (size < 3 || bytes[0] != '#' || bytes[1] != '!') return 0;
    if (size > 256) size = 256;
    const unsigned char *end = memchr(bytes, '\n', size);
    if (!end || memchr(bytes, 0, (size_t)(end - bytes))) return 0;
    const unsigned char *name = bytes + 2;
    while (name < end && (*name == ' ' || *name == '\t')) ++name;
    while (end > name && (end[-1] == ' ' || end[-1] == '\t')) --end;
    const unsigned char *option = name;
    while (option < end && *option != ' ' && *option != '\t') ++option;
    size_t length = (size_t)(option - name);
    if (!length || length >= sizeof command->interpreter) return 0;
    memset(command, 0, sizeof *command);
    memcpy(command->interpreter, name, length);
    while (option < end && (*option == ' ' || *option == '\t')) ++option;
    size_t n = (size_t)(end - option);
    if (n >= sizeof command->argument) return 0;
    memcpy(command->argument, option, n);
    const char *shell = command->interpreter, *arg = command->argument;
    if (!strcmp(shell, SESSION_PYTHON)) return !n;
    if (session_python_alias(command)) return 1;
    if (!strcmp(shell, "/usr/bin/env")) return !strcmp(arg, "bash") || !strcmp(arg, "sh");
    if (strcmp(shell, "/bin/sh") && strcmp(shell, "/bin/bash") &&
        strcmp(shell, "/usr/bin/sh") && strcmp(shell, "/usr/bin/bash")) return 0;
    return !n || (arg[0] == '-' && strspn(arg + 1, "efuvx") == n - 1);
}
#ifdef BUNDLE
enum { BUNDLE_LIMIT = 256, BUNDLE_SCRIPT = BUNDLE_LIMIT, BUNDLE_PYDOC };
struct program {
    slot count, entry, begin, end, objects[BUNDLE_LIMIT], initial;
};
struct source {
    slot offset, size;
    char path[80];
};
struct dependency {
    slot program;
    struct source file;
};
extern const slot bundle_extra_count __asm__("_bundle_extra_count");
extern const struct dependency bundle_extras[] __asm__("_bundle_extras");
extern const slot bundle_count __asm__("_bundle_count");
extern const struct program bundle_programs[] __asm__("_bundle_programs");
extern const unsigned char bundle_egl[] __asm__("_bundle_egl");
#ifdef LINXNU_VIM
int lx_vim_timer_active(void);
void lx_vim_delete_timer(void);
#endif
#if defined(LINXNU_CLIENT_EGL) && defined(LINXNU_DESKTOP_COMMANDS)
extern int session_graphics;
#endif
extern const struct source bundle_files[] __asm__("_bundle_files");
extern const unsigned char bundle_hashes[] __asm__("_bundle_hashes");
extern const unsigned char bundle_hash_end[] __asm__("_bundle_hash_end");
extern const slot glibc_count __asm__("_glibc_count");
void session_code(slot, slot);
#if (defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)) && defined(LINXNU_DESKTOP_COMMANDS)
int session_executable(void);
int session_reexec(int, int, int);
int session_resume(int, int, int (*)(slot, slot, int), int *, int *, int *);
#endif
#endif
struct launch {
#ifdef BUNDLE
    slot program;
#endif
    unsigned argc, envc;
    size_t used;
    size_t offsets[SESSION_ARGS];
    char data[SESSION_BYTES];
};
typedef int (*range_fn)(slot, slot, int);

enum { SESSION_SPAWN_SETPGROUP = 2, SESSION_SPAWN_SETSIGDEF = 4, SESSION_SPAWN_SETSIGMASK = 8 };
struct session_spawn_action { int fd, target; };
struct session_spawn_args {
    slot path, argv, envp, sigmask, sigdefault;
    int pgroup;
    unsigned flags, count;
    struct session_spawn_action actions[SESSION_MAX];
};
long session_parse_spawn(slot, range_fn, struct session_spawn_args *);
#ifdef LINXNU_SPAWN
long session_worker(const char *, int **, int, int, int *);
int session_worker_send(int, const void *, size_t);
int session_worker_parent(int);
int session_accept_worker(int, range_fn, int *, int *, int *);
void session_worker_services(int, int, int);
#endif
const char *session_cursor_file(slot, range_fn);
int session_cursors(syscall_fn);
int terminal_start(int);
long terminal_control(int, slot, slot, range_fn, pid_t);
long terminal_group(slot, slot, pid_t);
long terminal_select(int, const slot *, range_fn);
int session_server(syscall_fn, int (*)(int), const int *);
int root_client_start(int);
int root_client_profile(long, struct session_profile *);
int session_profile(int, long, struct session_profile *);
long root_client_digests(slot, slot, unsigned char *, size_t);
int session_transfer(int, void *, size_t, int);
ssize_t session_send(int, void *, size_t, int, int);
ssize_t session_receive(int, void *, size_t, int *, int);
long session_watch(int, slot, int *);
long session_wal_region(int, slot, slot, slot, int *);
long session_wal_map(const slot *);
long session_exchange(int, struct packet *, int);
int session_begin(int, enum session_io, range_fn, int);
struct pollfd session_pollfd(int, short);
long session_call(const slot *);
const struct launch *session_args(void);
