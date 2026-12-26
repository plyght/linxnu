#include "qt_files.h"
#include "../core/host.h"
#include <string.h>

#ifdef LINXNU_QT_ROOT
#include "events.h"
int desktop_root_resource(const char *);
#endif

enum { PATH_SIZE = 512, FDCWD = -100, READ_ONLY = 1, WRITABLE = 2, PARENT = 3 };

static int within(const char *path, const char *base) {
    size_t n = strlen(base);
    return !strncmp(path, base, n) && (!path[n] || path[n] == '/');
}

static const char *runtime_relative(const char *path) {
#ifdef LINXNU_QT_ROOT
    return desktop_runtime_relative(path);
#else
    return within(path, "/tmp") ? path + 4 : NULL;
#endif
}

static int scope(const char *path) {
    const char *relative = runtime_relative(path);
    if ((relative && within(relative, "/quickshell")) || within(path, "/tmp/fontconfig")) return WRITABLE;
    if (relative && !*relative) return PARENT;
#ifdef LINXNU_QT_ROOT
    if (!strcmp(path, "/run") || !strcmp(path, "/run/user")) return PARENT;
#endif
#ifdef LINXNU_POND
#ifdef LINXNU_QT_EGL
    if (within(path, "/usr/lib/qt6/qml/QtQuick")) return READ_ONLY;
#endif
    if (!strcmp(path, "/usr/lib/qt6/qml") || within(path, "/usr/lib/qt6/qml/QtCore") ||
        !strcmp(path, "/usr/lib/libQt6QmlCore.so.6")) return READ_ONLY;
#endif
    if (!strcmp(path, "/usr/lib/locale/C.utf8/LC_CTYPE") ||
        within(path, "/etc/xdg/quickshell") || within(path, "/etc/fonts") ||
        within(path, "/usr/lib/qt6/plugins") || within(path, "/usr/share")) return READ_ONLY;
    if (!strcmp(path, "/") || !strcmp(path, "/tmp") || !strcmp(path, "/etc") ||
        !strcmp(path, "/etc/xdg") || !strcmp(path, "/usr") || !strcmp(path, "/usr/lib") ||
        !strcmp(path, "/usr/lib/qt6")) return PARENT;
    return 0;
}

static int copy_path(char *path, word address, thread_range valid) {
    for (word i = 0; i < PATH_SIZE; ++i) {
        if (address + i < address || !valid(address + i, 1, 0)) return -14;
        unsigned char c = *(const unsigned char *)(address + i);
        path[i] = (char)c;
        if (!c) return 0;
        if (c < 32 || c > 126) return -13;
    }
    return -36;
}

static int absolute(char *path, int dir, syscall_fn call) {
    if (path[0] != '/') {
        if (dir != FDCWD) return -9;
        char cwd[PATH_SIZE];
        long args[6] = {(long)cwd, sizeof cwd};
        long n = call(17, args);
        if (n < 0) return (int)n;
        if (n < 2 || n > PATH_SIZE || cwd[n - 1]) return -5;
        if (n == 2) --n;
        else cwd[n - 1] = '/';
        char *file = path + (!strncmp(path, "./", 2) ? 2 : 0);
        size_t length = strlen(file) + 1;
        if ((word)n + length > PATH_SIZE) return -36;
        memmove(path + n, file, length);
        memcpy(path, cwd, (size_t)n);
    }
    for (char *p = path + 1; *p; ++p) {
        if (p[-1] != '/') continue;
        if (*p == '/' || !strncmp(p, "./", 2) ||
            (!strncmp(p, "..", 2) && (!p[2] || p[2] == '/'))) return -13;
    }
    return 0;
}

static long file_type(syscall_fn call, const char *path) {
    unsigned stat[32] = {0};
    long args[6] = {FDCWD, (long)path, (long)stat, 0x100};
    long rc = call(79, args);
    return rc < 0 ? rc : (stat[4] & 0170000);
}

static long check_links(syscall_fn call, char *path, int follow) {
    for (char *p = path + 1; ; ++p) {
        if (*p && *p != '/') continue;
        if (!*p && !follow) return 0;
        char c = *p;
        *p = 0;
        long type = file_type(call, path);
        *p = c;
        if (type == 0120000) return -40;
        if (type == -2) return 0;
        if (type < 0) return type;
        if (!c) return 0;
    }
}

static long link_directory(syscall_fn call, thread_range valid, word address, const char *path) {
    char target[PATH_SIZE];
    int rc = copy_path(target, address, valid);
    if (rc) return rc;
    if (target[0] != '/' || absolute(target, FDCWD, call)) return -13;
    const char *to = runtime_relative(target), *from = runtime_relative(path);
    if (!to || !from) return -13;
    int instance = within(to, "/quickshell/by-id") &&
                   (within(from, "/quickshell/by-shell") || within(from, "/quickshell/by-pid"));
    if (!instance && !(within(to, "/quickshell/by-shell") && within(from, "/quickshell/by-path"))) return -13;
    long error = check_links(call, target, 1);
    if (error) return error;
    long type = file_type(call, target);
    if (type < 0) return type;
    if (type != 0040000) return -20;
    long args[6] = {(long)target, FDCWD, (long)path};
    return call(36, args);
}

static long open_file(service_fn dispatch, const char *path, int access, word flags, word mode) {
    if (access == PARENT) return -13;
    word write_flags = 3 | 0100 | 0200 | 01000 | 02000;
    if (access != WRITABLE && (flags & write_flags)) return -13;
    if (flags & ~(write_flags | 04000 | 040000 | 0100000 | 0400000 | 02000000)) return -22;
    if ((flags & 3) == 3) return -22;
    word translated = (flags & (write_flags | 04000 | 02000000)) |
                      ((flags & (040000 | 0100000)) << 2) | ((flags & 0400000) >> 2);
    word request[9] = {(word)path, translated, mode & 0600, [8] = STREAM_OPEN};
    return dispatch(request, NULL, NULL, NULL);
}

static long descriptor(service_fn dispatch, word fd) {
    word request[9] = {fd, [8] = STREAM_FD};
    return dispatch(request, NULL, NULL, NULL);
}

static long metadata(syscall_fn call, thread_range valid, const word *r, long fd, const char *path) {
    word nr = r[8];
    long args[6] = {fd, (long)path, (long)r[2], (long)r[3]};
    if (nr == 48 || nr == 439) return call(nr, args);
    word output = nr == 291 ? 4 : nr == 44 ? 1 : 2;
    word n = nr == 291 ? 256 : nr == 79 ? 128 : nr == 44 ? 120 : r[3];
    long buffer[512] = {0};
    if (!n || n > sizeof buffer) return -22;
    if (!valid(r[output], n, 1)) return -14;
    args[output] = (long)buffer;
    long rc = call(nr, args);
    if (rc < 0) return rc;
    if (nr == 78) {
        if ((word)rc > n) return -5;
        n = (word)rc;
    }
    memcpy((void *)r[output], buffer, n);
    return rc;
}

static long on_descriptor(const word *r, syscall_fn call, service_fn dispatch, thread_range valid) {
    long fd = descriptor(dispatch, r[0]);
    if (fd < 0) return fd;
    if (r[8] != 25) return metadata(call, valid, r, fd, "");
    long lock[4];
    if (!valid(r[2], sizeof lock, 0) || (r[1] == 5 && !valid(r[2], sizeof lock, 1))) return -14;
    memcpy(lock, (const void *)r[2], sizeof lock);
    long args[6] = {fd, (long)r[1], (long)lock};
    long rc = call(25, args);
    if (!rc && r[1] == 5) memcpy((void *)r[2], lock, sizeof lock);
    return rc;
}

int qt_files_call(const word *r, syscall_fn ram_call, service_fn dispatch,
                  thread_range valid, long *result) {
    word nr = r[8];
    if (nr == 17 || nr == 61) {
        if (nr == 61 && (r[0] < 3 || r[0] >= 64)) return 0;
        *result = dispatch(r, valid, NULL, NULL);
        return 1;
    }
    if (nr == 44 || (nr == 25 && (r[1] == 5 || r[1] == 6))) {
        if (r[0] < 3 || r[0] >= 64) return 0;
        *result = on_descriptor(r, ram_call, dispatch, valid);
        return 1;
    }
    if (nr != 34 && nr != 35 && nr != 36 && nr != 48 && nr != 49 &&
        nr != 56 && nr != 78 && nr != 79 && nr != 291 && nr != 439) return 0;
    int dir = nr == 49 ? FDCWD : (int)r[nr == 36 ? 1 : 0];
    if (dir != FDCWD && (unsigned)dir >= 64) return 0;
    char path[PATH_SIZE];
    *result = copy_path(path, r[nr == 49 ? 0 : nr == 36 ? 2 : 1], valid);
    if (*result) return 1;
    if (!path[0]) {
        if ((nr == 79 || nr == 291) && ((nr == 79 ? r[3] : r[2]) & 0x1000)) {
            if (dir < 3) return 0;
            *result = on_descriptor(r, ram_call, dispatch, valid);
        } else *result = -2;
        return 1;
    }
    if (nr == 78 && !strcmp(path, "/proc/self/exe")) return 0;
#ifdef LINXNU_QT_EGL
    if (nr == 56 && (!strcmp(path, "/usr/lib/qt6/plugins/wayland-graphics-integration-client/libqt-plugin-wayland-egl.so") ||
                     !strcmp(path, "/usr/lib/libwayland-egl.so.1"))) return 0;
#endif
#ifdef LINXNU_POND
    if (nr == 56 && (!strcmp(path, "/usr/lib/qt6/qml/QtCore/libqtqmlcoreplugin.so") ||
                     !strcmp(path, "/usr/lib/libQt6QmlCore.so.6"))) return 0;
#endif
    if (nr == 56 && (!strcmp(path, "/usr/lib/qt6/plugins/platforms/libqwayland.so") ||
                     !strcmp(path, "/usr/lib/qt6/plugins/wayland-shell-integration/libxdg-shell.so")))
        return 0;
    *result = absolute(path, dir, ram_call);
    if (*result) return 1;
    int access = scope(path);
#ifdef LINXNU_QT_ROOT
    if (access == READ_ONLY && !desktop_root_resource(path)) {
        *result = -2;
        return 1;
    }
#endif
    if (!access || ((nr == 34 || nr == 35 || nr == 36) && access != WRITABLE) ||
        ((nr == 48 || nr == 439) && (r[2] & 2) && access != WRITABLE)) {
        *result = -13;
        return 1;
    }
    int follow = nr != 34 && nr != 35 && nr != 36 && nr != 78 &&
                 !(nr == 79 && (r[3] & 0x100)) && !(nr == 291 && (r[2] & 0x100));
    *result = check_links(ram_call, path, follow);
    if (*result) return 1;
    long args[6] = {FDCWD, (long)path, (long)r[2]};
    switch (nr) {
    case 34:
        args[2] &= 0700;
        *result = ram_call(34, args);
        break;
    case 35:
        *result = (r[2] & ~0x200ul) ? -22 : ram_call(35, args);
        break;
    case 36:
        *result = link_directory(ram_call, valid, r[0], path);
        break;
    case 49:
        args[0] = (long)path;
        *result = access == PARENT ? -13 : ram_call(49, args);
        break;
    case 56:
        *result = open_file(dispatch, path, access, r[2], r[3]);
        break;
    default:
        *result = metadata(ram_call, valid, r, FDCWD, path);
    }
    return 1;
}
