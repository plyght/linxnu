#include "../macos/qt_files.h"
#include "../core/host.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

int desktop_assets(syscall_fn);

static syscall_fn ram_call;
static service_fn dispatch;
static struct {
    char path[600], target[512], data[4096];
    long lock[4], stat[32];
} guest;

static int region(word address, word size, int write) {
    word start = (word)&guest;
    if (write && address < (word)guest.data) return 0;
    return size <= sizeof guest && address - start <= sizeof guest - size;
}

static word name(const char *path) {
    if (strlen(path) >= sizeof guest.path) abort();
    return (word)strcpy(guest.path, path);
}

static long request(word nr, word x, word y, word z, word a, word b) {
    word r[9] = {x, y, z, a, b, [8] = nr};
    long result;
    if (qt_files_call(r, ram_call, dispatch, region, &result)) return result;
    return dispatch(r, region, NULL, NULL);
}

static int ignored(word nr, word x, word y, word z) {
    word r[9] = {x, y, z, [8] = nr};
    long result;
    return !qt_files_call(r, ram_call, dispatch, region, &result);
}

static int entries(const char *path, const char *expected) {
    long fd = request(56, -100, name(path), 02044000, 0, 0);
    if (fd < 3 || fd >= 64 || request(25, fd, 1, 0, 0, 0) != 1) return __LINE__;
    long count = request(61, fd, (word)guest.data, sizeof guest.data, 0, 0);
    if (count <= 0 || request(57, fd, 0, 0, 0, 0)) return __LINE__;
    int found = 0;
    for (long i = 0; i < count;) {
        unsigned short size;
        if (count - i < 20) return __LINE__;
        memcpy(&size, guest.data + i + 16, sizeof size);
        if (size < 20 || size > count - i || !memchr(guest.data + i + 19, 0, size - 19))
            return __LINE__;
        if (!strcmp(guest.data + i + 19, expected)) ++found;
        i += size;
    }
    return found == 1 ? 0 : __LINE__;
}

static int assets(void) {
    const char *ctype = "/usr/lib/locale/C.utf8/LC_CTYPE";
    long locale = request(56, -100, name(ctype), 02000000, 0, 0);
    if (locale < 3 || request(63, locale, (word)guest.data, 4, 0, 0) != 4 ||
        memcmp(guest.data, "\x20\x07\x09\x20", 4) || request(57, locale, 0, 0, 0, 0) ||
        request(56, -100, name(ctype), 01001, 0, 0) != -13) return __LINE__;
    const char *dir = "/etc/xdg/quickshell";
    if (entries(dir, "shell.qml") || entries("/usr/lib/qt6/plugins/platforms", "libqwayland.so") ||
        entries("/usr/lib/qt6/plugins/wayland-shell-integration", "libxdg-shell.so")) return __LINE__;
#ifdef LINXNU_POND
    const char *calendar = "/etc/xdg/quickshell/calendar";
    const char *notifications = "/etc/xdg/quickshell/notifications";
    if (entries(dir, "LICENSE") || entries(dir, "Workspaces.qml") || entries(dir, "NiriMsg.qml") || entries(dir, "Card.qml") ||
        entries(dir, "Toggle.qml") || entries("/etc/xdg/quickshell/themes", "Daylight.qml") ||
        entries(dir, "PondDesktop.qml") || entries(dir, "NiriEvents.qml") || entries(calendar, "Clock.qml") ||
        entries("/etc/xdg/quickshell/wallpaper/daylight", "Sky.qml") ||
        entries("/etc/xdg/quickshell/wallpaper/daylight", "SkyState.js") ||
        entries("/etc/xdg/quickshell/wallpaper/daylight", "sky.frag.qsb") ||
        entries("/etc/xdg/quickshell/wallpaper/desktop", "Content.qml") ||
        entries("/etc/xdg/quickshell/wallpaper/desktop", "Window.qml") ||
        entries("/etc/xdg/quickshell/wallpaper/desktop", "dither.frag.qsb") ||
        entries(dir, "IconButton.qml") || entries(dir, "PanelBackground.qml") || entries(dir, "HoverAnimation.qml") ||
        entries(calendar, "Card.qml") || entries(calendar, "Window.qml") || entries(calendar, "Dates.js") ||
        entries(dir, "Motion.qml") || entries(dir, "Notifications.qml") || entries(dir, "AppMenu.qml") ||
        entries(dir, "WindowPicker.qml") || entries(dir, "ScrollWheel.qml") || entries(dir, "ClockSwitch.qml") ||
        entries(dir, "HomeFiles.qml") ||
        entries(dir, "WorkspaceMap.qml") || entries(dir, "Displays.qml") ||
        entries("/etc/xdg/quickshell/minimap", "Map.qml") || entries("/etc/xdg/quickshell/minimap", "DragSession.qml") ||
        entries("/etc/xdg/quickshell/minimap", "WindowIcon.qml") || entries("/etc/xdg/quickshell/minimap", "PlusButton.qml") ||
        entries(dir, "AppSearch.qml") || entries(dir, "Field.qml") || entries(dir, "Shadow.qml") ||
        entries("/etc/xdg/quickshell/settings", "Dropdown.qml") ||
        entries("/etc/xdg/quickshell/settings", "Switcher.qml") ||
        entries(dir, "Appearance.qml") ||
        entries("/etc/xdg/quickshell/settings/appearance", "Panel.qml") ||
        entries("/etc/xdg/quickshell/settings/appearance", "ThemeButton.qml") ||
        entries(notifications, "Card.qml") || entries(notifications, "CloseButton.qml") ||
        entries(notifications, "CenterWindow.qml") ||
        entries(notifications, "State.qml") || entries(notifications, "Style.qml") ||
        entries("/usr/lib/qt6/qml/QtCore", "qmldir") ||
        !ignored(56, -100, name("/usr/lib/qt6/qml/QtCore/libqtqmlcoreplugin.so"), 0) ||
        !ignored(56, -100, name("/usr/lib/libQt6QmlCore.so.6"), 0) ||
        request(56, -100, name("/usr/lib/qt6/qml/QtCore/qmldir"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/etc/xdg/quickshell/calendar/Dates.js"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/etc/xdg/quickshell/notifications/Card.qml"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/etc/xdg/quickshell/Notifications.qml"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/etc/xdg/quickshell/AppMenu.qml"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/etc/xdg/quickshell/wallpaper/daylight/sky.frag.qsb"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/etc/xdg/quickshell/WindowPicker.qml"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/etc/xdg/quickshell/ClockSwitch.qml"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/etc/xdg/quickshell/HomeFiles.qml"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/etc/xdg/quickshell/Toggle.qml"), 01001, 0, 0) != -13) return __LINE__;
#ifdef LINXNU_QT_EGL
    if (entries("/usr/lib/qt6/qml/QtQuick/Controls", "libqtquickcontrols2plugin.so") ||
        entries("/usr/lib/qt6/qml/QtQuick/Controls/Basic", "qmldir") ||
        entries("/usr/lib/qt6/qml/QtQuick/Controls/Fusion/impl", "qmldir") ||
        entries("/usr/lib/qt6/qml/QtQuick/Controls/impl", "qmldir") ||
        entries("/usr/lib/qt6/qml/QtQuick/Templates", "qmldir") ||
        entries("/usr/lib/qt6/qml/QtQuick/Effects", "qmldir") ||
        entries("/usr/lib/qt6/qml/QtQuick/Shapes", "qmldir") ||
        entries("/usr/lib/qt6/qml/QtQuick/Window", "qmldir") ||
        request(56, -100, name("/usr/lib/qt6/qml/QtQuick/Controls/qmldir"), 01001, 0, 0) != -13 ||
        request(56, -100, name("/usr/lib/qt6/qml/QtQuick/../QtCore/qmldir"), 0, 0, 0) != -13) return __LINE__;
#endif
#endif
    if (request(49, name(dir), 0, 0, 0, 0) ||
        request(17, (word)guest.data, sizeof guest.data, 0, 0, 0) != (long)strlen(dir) + 1 ||
        strcmp(guest.data, dir) || request(48, -100, name("./shell.qml"), 4, 0, 0) ||
        request(439, -100, name("shell.qml"), 2, 0, 0) != -13) return __LINE__;
    long fd = request(56, -100, name("shell.qml"), 02000000, 0, 0);
    if (fd < 3 || request(63, fd, (word)guest.data, 6, 0, 0) != 6 ||
        memcmp(guest.data, "import", 6) || request(64, fd, (word)guest.data, 1, 0, 0) != -9 ||
        request(79, fd, name(""), (word)guest.stat, 0x1800, 0) ||
        (guest.stat[2] & 0177777) != 0100444 ||
        request(291, fd, name(""), 0x1800, 0xfff, (word)guest.stat) ||
        request(44, fd, (word)guest.stat, 0, 0, 0) || !guest.stat[0] ||
        request(57, fd, 0, 0, 0, 0) || request(44, fd, (word)guest.stat, 0, 0, 0) != -9)
        return __LINE__;
    return 0;
}

static int runtime(void) {
    const char *id = "/tmp/quickshell/by-id/mh6izjmqt";
    const char *alias = "/tmp/quickshell/by-pid/1";
    if (request(34, -100, name("/tmp/quickshell/."), 0777, 0, 0) != -2 ||
        request(34, -100, name("/tmp/quickshell"), 0777, 0, 0) ||
        request(34, -100, name("/tmp/quickshell/."), 0777, 0, 0) != -17 ||
        request(34, -100, name("/tmp/quickshell/by-id"), 0777, 0, 0) ||
        request(34, -100, name(id), 0777, 0, 0) ||
        request(34, -100, name("/tmp/quickshell/by-pid"), 0777, 0, 0)) return __LINE__;
    word target = (word)strcpy(guest.target, id);
    if (request(36, target, 0, name(alias), 0, 0) ||
        request(78, -100, name(alias), (word)guest.data, 1023, 0) != (long)strlen(id) ||
        memcmp(guest.data, id, strlen(id)) ||
        request(56, -100, name("/tmp/quickshell/by-pid/1/file"), 0101, 0600, 0) != -40 ||
        request(35, -100, name(alias), 0, 0, 0)) return __LINE__;
    long fd = request(56, -100, name("/tmp/quickshell/by-id/mh6izjmqt/log.log"), 02001102, 0666, 0);
    strcpy(guest.data, "Quickshell");
    if (fd < 3 || request(64, fd, (word)guest.data, 10, 0, 0) != 10 ||
        request(67, fd, (word)guest.data + 16, 10, 0, 0) != 10 ||
        memcmp(guest.data, guest.data + 16, 10) || request(57, fd, 0, 0, 0, 0) ||
        entries(id, "log.log")) return __LINE__;
    return 0;
}

static int locking(void) {
    const char *path = "/tmp/quickshell/by-id/mh6izjmqt/instance.lock";
    long fd = request(56, -100, name(path), 02001102, 0666, 0);
    if (fd < 3 || request(25, fd, 6, ~0ul, 0, 0) != -14) return __LINE__;
    guest.lock[0] = 1;
    if (request(25, fd, 6, (word)guest.lock, 0, 0)) return __LINE__;
    long args[6] = {-100, (long)path, 2};
    long other = ram_call(56, args);
    long lock[4] = {1};
    long conflict[6] = {other, 37, (long)lock};
    if (other < 0 || ram_call(25, conflict) != -11 ||
        request(57, fd, 0, 0, 0, 0) || ram_call(25, conflict)) return __LINE__;
    fd = request(56, -100, name(path), 2, 0, 0);
    if (fd < 3 || request(25, fd, 6, (word)guest.lock, 0, 0) != -11 ||
        request(25, fd, 5, (word)guest.lock, 0, 0) || (guest.lock[0] & 0xffff) != 1 ||
        request(57, fd, 0, 0, 0, 0)) return __LINE__;
    long close_args[6] = {other};
    return ram_call(57, close_args) ? __LINE__ : 0;
}

static int boundaries(void) {
    const char *log = "/tmp/quickshell/by-id/mh6izjmqt/log.log";
    long link[6] = {(long)"/dev", -100, (long)"/tmp/quickshell/by-pid/device"};
    if (ram_call(36, link) ||
        request(56, -100, name("/tmp/quickshell/by-pid/device/null"), 0, 0, 0) != -40 ||
        request(48, -100, name("/tmp/quickshell/by-pid/device/null"), 0, 0, 0) != -40 ||
        request(49, name("/tmp/quickshell/by-pid/device"), 0, 0, 0, 0) != -40 ||
        request(35, -100, name("/tmp/quickshell/by-pid/device"), 0, 0, 0)) return __LINE__;
    if (request(STREAM_OPEN, name("/dev/null"), 0, 0, 0, 0) >= 0) return __LINE__;
    for (long fd = 3; fd < 64; ++fd)
        if (request(56, -100, name("shell.qml"), 0, 0, 0) != fd ||
            request(STREAM_FD, fd, 0, 0, 0, 0) >= 0) return __LINE__;
    if (request(56, -100, name(log), 01001, 0, 0) != -24) return __LINE__;
    for (long fd = 3; fd < 64; ++fd)
        if (request(57, fd, 0, 0, 0, 0)) return __LINE__;
    memset(guest.data, 0, sizeof guest.data);
    if (request(56, -100, name(log), 0, 0, 0) != 3 ||
        request(63, 3, (word)guest.data, 10, 0, 0) != 10 ||
        memcmp(guest.data, "Quickshell", 10) || request(57, 3, 0, 0, 0, 0)) return __LINE__;
    return 0;
}

static int restrictions(void) {
    const char *denied[] = {"/dev/null", "/tmp/quickshell2/a", "/tmp/quickshell/../bad",
                            "/tmp/quickshell//bad", "../bad", "shell.qml", "./shell.qml",
                            "/etc/fonts/fonts.conf", "/usr/share/fonts/TTF/DejaVuSans.ttf"};
    for (word i = 0; i < sizeof denied / sizeof *denied; ++i)
        if (request(56, -100, name(denied[i]), 01001, 0, 0) != -13 ||
            request(35, -100, name(denied[i]), 0, 0, 0) != -13) return __LINE__;
    word invalid = (word)strcpy(guest.target, "/dev");
    if (request(36, invalid, 0, name("/tmp/quickshell/by-pid/1"), 0, 0) != -13 ||
        request(49, name("/dev"), 0, 0, 0, 0) != -13 ||
        request(56, -100, ~0ul, 0, 0, 0) != -14 ||
        request(79, -100, name("shell.qml"), (word)guest.target, 0, 0) != -14 ||
        request(291, -100, name("shell.qml"), 0, 0xfff, ~0ul) != -14) return __LINE__;
    memset(guest.path, 'x', sizeof guest.path);
    if (request(56, -100, (word)guest.path, 0, 0, 0) != -36) return __LINE__;
    if (!ignored(56, -100, name("/usr/lib/qt6/plugins/platforms/libqwayland.so"), 0) ||
        !ignored(56, -100, name("/usr/lib/qt6/plugins/wayland-shell-integration/libxdg-shell.so"), 0) ||
        !ignored(78, -100, name("/proc/self/exe"), 0) || !ignored(25, 64, 6, 0) ||
        !ignored(61, 64, 0, 0) || !ignored(291, 1024, name(""), 0x1800) ||
        !ignored(44, 1024, 0, 0) || !ignored(71, 3, 0, 0)) return __LINE__;
    return 0;
}

static int exercise(linux_uname_fn identity, service_fn service, syscall_fn call) {
    (void)identity;
    ram_call = call;
    dispatch = service;
    if (desktop_assets(call)) return 1;
    int rc = assets();
    if (!rc) rc = runtime();
    if (!rc) rc = restrictions();
    if (!rc) rc = boundaries();
    if (!rc) rc = locking();
    if (rc) fprintf(stderr, "Quickshell file check failed at line %d\n", rc);
    return rc;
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
    puts("PASS Quickshell guest directories, logs, locks, links, read-only assets and descriptor isolation");
    return 0;
}
