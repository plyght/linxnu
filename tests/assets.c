#include "../macos/port.h"
#include "../macos/disposition.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

int desktop_assets(syscall_fn);
extern const unsigned char assets[] __asm__("_lx_assets");
extern const unsigned char assets_end[] __asm__("_lx_assets_end");
extern const char keymap[] __asm__("_lx_keymap");
extern const char keymap_end[] __asm__("_lx_keymap_end");
#ifdef LINXNU_QT
extern const unsigned char platform[] __asm__("_lx_qt_platform");
extern const unsigned char platform_end[] __asm__("_lx_qt_platform_end");
extern const unsigned char shell[] __asm__("_lx_qt_shell");
extern const unsigned char shell_end[] __asm__("_lx_qt_shell_end");
#ifdef LINXNU_POND
enum { POND_DIRS = 41, POND_FILES = 97 };
extern const unsigned char qt_core[] __asm__("_lx_qt_core");
extern const unsigned char qt_core_end[] __asm__("_lx_qt_core_end");
#endif
#endif

static int conflicts(syscall_fn call) {
    long link[6] = {(long)"/", -100, (long)"/etc"};
    long unlink[6] = {-100, (long)"/etc"};
    long file[6] = {-100, (long)"/etc", 0301, 0600};
    if (!desktop_assets(NULL) || call(36, link) || !desktop_assets(call) || call(35, unlink))
        return 1;
    long fd = call(56, file);
    long close_args[6] = {fd};
    return fd < 0 || call(57, close_args) || !desktop_assets(call) || call(35, unlink);
}

static int check_file(syscall_fn call, const char *path, const unsigned char *data, unsigned size) {
    long args[6] = {-100, (long)path};
    long fd = call(56, args);
    if (fd < 0) return 1;
    unsigned char buf[4096];
    while (size) {
        unsigned n = size < sizeof buf ? size : sizeof buf;
        long read_args[6] = {fd, (long)buf, n};
        if (call(63, read_args) != (long)n || memcmp(buf, data, n)) break;
        size -= n;
        data += n;
    }
    long read_args[6] = {fd, (long)buf, 1};
    long close_args[6] = {fd};
    long extra = call(63, read_args);
    return call(57, close_args) || size || extra;
}

static int region(unsigned long address, unsigned long length, int write) {
    (void)write;
    return address && length <= 4096;
}

static long request(service_fn service, unsigned nr, long a, long b, long c) {
    const unsigned long args[9] = {a, b, c, 0, 0, 0, 0, 0, nr};
    return service(args, region, NULL, NULL);
}

static int permissions(service_fn service) {
    long directory = (long)"/usr/share/fonts/TTF";
    long path = (long)"/usr/share/fonts/TTF/DejaVuSans.ttf";
    long fd = request(service, 56, -100, directory, 02000000 | 040000 | 04000);
    unsigned char entries[4096];
    if (fd < 0 || request(service, 25, fd, 1, 0) != 1 ||
        (request(service, 25, fd, 3, 0) & 0344000) != 044000 ||
        request(service, 61, fd, (long)entries, sizeof entries) <= 0 ||
        request(service, 57, fd, 0, 0)) return 1;
    fd = request(service, 56, -100, path, 0100000 | 0400000);
    if (fd < 0 || request(service, 63, fd, (long)entries, 4) != 4 ||
        memcmp(entries, "\0\1\0\0", 4) || request(service, 64, fd, (long)entries, 4) != -9 ||
        request(service, 57, fd, 0, 0)) return 1;
    return request(service, 56, -100, path, 040000) != -20 ||
           request(service, 56, -100, path, 1) != -13 ||
           request(service, 35, -100, path, 0) != -13 ||
           request(service, 56, -100, (long)"/usr/share/../fonts", 0) != -13 ||
           request(service, 56, -100, (long)"/etc/fonts//fonts.conf", 0) != -13 ||
           request(service, 56, -100, (long)"/etc/passwd", 0) != -13;
}

static int dispositions(syscall_fn call) {
    unsigned long address = (unsigned long)dispositions;
    unsigned long action[] = {address, 0x40000004, ~0ul, 0x40};
    unsigned long saved[4], current[4];
    unsigned long request[] = {7, (unsigned long)action, (unsigned long)saved, 8};
    if (guest_bus_action(call, region, address, address + 4, request)) return 1;
    request[1] = 0;
    request[2] = (unsigned long)current;
    if (guest_bus_action(call, region, address, address + 4, request) ||
        current[0] != address || current[1] != action[1] || current[2] || current[3] != action[3]) return 1;
    request[1] = (unsigned long)action;
    request[2] = 0;
    if (guest_bus_action(call, region, address + 4, address + 8, request) != -13) return 1;
    action[1] |= 0x04000000;
    if (guest_bus_action(call, region, address, address + 4, request) != -95) return 1;
    request[1] = (unsigned long)saved;
    return guest_bus_action(call, region, address, address + 4, request) != 0;
}

static int exercise(linux_uname_fn identity, service_fn service, syscall_fn call) {
    (void)identity;
    if (dispositions(call)) return 1;
    if (conflicts(call) || desktop_assets(call) || !desktop_assets(call) || permissions(service)) return 1;
    const unsigned char *data = assets;
    unsigned count = 0, directories = 0;
    while ((uintptr_t)data < (uintptr_t)assets_end) {
        uint16_t n;
        uint32_t size;
        memcpy(&n, data, 2);
        memcpy(&size, data + 2, 4);
        data += 6;
        unsigned char stat[128] = {0};
        long probe[6] = {-100, (long)data, (long)stat, 0x100};
        if (call(79, probe)) return 1;
        unsigned mode;
        memcpy(&mode, stat + 16, sizeof mode);
        if (mode != (size ? 0100444u : 0040755u)) return 1;
        if (size) {
            if (check_file(call, (const char *)data, data + n, size)) return 1;
            ++count;
        } else ++directories;
        data += n + size;
    }
#ifdef LINXNU_QT
#ifdef LINXNU_POND
    if (directories != POND_DIRS || count != POND_FILES || (uintptr_t)qt_core_end - (uintptr_t)qt_core != 67936 ||
        check_file(call, "/usr/lib/qt6/qml/QtCore/libqtqmlcoreplugin.so", qt_core, 67936)) return 1;
#else
    if (directories != 30 || count != 42) return 1;
#endif
    if ((uintptr_t)platform_end - (uintptr_t)platform != 67936 ||
        (uintptr_t)shell_end - (uintptr_t)shell != 199768 ||
        check_file(call, "/usr/lib/qt6/plugins/platforms/libqwayland.so", platform, 67936) ||
        check_file(call, "/usr/lib/qt6/plugins/wayland-shell-integration/libxdg-shell.so", shell, 199768))
        return 1;
#else
    if (directories != 21 || count != 37) return 1;
#endif
    return (uintptr_t)keymap_end - (uintptr_t)keymap != 71417 ||
           strlen(keymap) != 71416 || strncmp(keymap, "xkb_keymap {", 12);
}

static void output(const char *text, int n) {
    if (n > 0) fwrite(text, 1, (size_t)n, stderr);
}

static unsigned long long now(void) {
    struct timespec time;
    if (clock_gettime(CLOCK_MONOTONIC, &time)) abort();
    return 1000000000ull * time.tv_sec + time.tv_nsec;
}

int main(void) {
    size_t size = 96ul << 20;
    void *arena = calloc(1, size);
    if (!arena) return 1;
    long rc = linxnu_run(arena, size, output, now, exercise);
    free(arena);
    if (rc <= 0) return 1;
#ifdef LINXNU_POND
    printf("PASS %d directories and %d files in Linux RAM, Pond controls and QtCore plugin verified\n",
           POND_DIRS, POND_FILES);
#elif defined(LINXNU_QT)
    puts("PASS 30 directories and 42 files in Linux RAM, UTF-8, Quickshell QML and Qt plugins verified");
#else
    puts("PASS Linux SIGBUS registration, 21 directories and 37 desktop files in RAM, read-only fonts and XKB keymap");
#endif
    return 0;
}
