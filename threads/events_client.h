#include "events_rights.h"

static int exchange_files(int seat) {
    int first = desktop_listener_connect(DESKTOP_WAYLAND, 5000);
    if (first < 0) return 0;
    int second = desktop_listener_connect(DESKTOP_WAYLAND, 5000);
    int pool = -1, extra = -1, received = -1, legacy = -1, ok = 0;
    if (second < 0 || desktop_wayland_pool(-1, 64) != -9 ||
        desktop_wayland_pool(first, 0) != -22 || desktop_wayland_pool(first, (128u << 20) + 1) != -22)
        goto done;
    pool = desktop_wayland_pool(first, 64);
    extra = desktop_wayland_pool(first, 4);
    if (pool < 0 || extra < 0 || fcntl(pool, F_GETFD) != FD_CLOEXEC ||
        pwrite(pool, "rgb", 4, 0) != 4 || !pass_fd(second, pool, 'a') ||
        !pass_fd(first, seat, 'b') || !pass_fd(first, pool, 'c') || !pass_fd(first, pool, 'd') ||
        !pass_fd(first, extra, 'e') || !pass_fd(first, extra, 'f') ||
        !pass_fd(first, second, 'g') || !take_fd(first, &received, 'h', 1)) goto done;
    if (desktop_wayland_allowed(NULL, received) || desktop_wayland_keymap(second, received) ||
        !desktop_wayland_keymap(first, received) || desktop_wayland_keymap(first, received) ||
        fcntl(received, F_GETFD) != FD_CLOEXEC) goto done;
    char buf[sizeof "xkb_keymap {};"];
    if (pread(received, buf, sizeof buf, 0) != sizeof buf || memcmp(buf, "xkb_keymap {};", sizeof buf) ||
        pread(pool, buf, 4, 0) != 4 || memcmp(buf, "bgr", 4)) goto done;
    if (!take_fd(first, &legacy, 'k', 1) || desktop_wayland_allowed(NULL, legacy) ||
        desktop_wayland_keymap(second, legacy) || !desktop_wayland_keymap(first, legacy) ||
        desktop_wayland_keymap(first, legacy) || fcntl(legacy, F_GETFD) != FD_CLOEXEC ||
        pread(legacy, buf, sizeof buf, 0) != sizeof buf || memcmp(buf, "xkb_keymap {};", sizeof buf))
        goto done;
#ifdef __linux__
    if (pwrite(legacy, buf, sizeof buf, 0) != -1 || errno != EPERM ||
        ftruncate(legacy, 0) != -1 || errno != EPERM) goto done;
#endif
    int flags = 0;
#ifdef MSG_NOSIGNAL
    flags = MSG_NOSIGNAL;
#endif
    if (send(first, "y", 1, flags) != 1) goto done;
    int unclaimed;
    if (!take_fd(second, &unclaimed, 'i', 1) || close(unclaimed)) goto done;
    for (int i = 0; i < 63; ++i) {
        int fd = desktop_wayland_pool(second, 1);
        if (fd < 0 || close(fd)) goto done;
    }
    if (desktop_wayland_pool(first, 1) != -24) goto done;
    desktop_wayland_disconnect(second);
    second = -1;
    for (int i = 0; i < 64; ++i) {
        int fd = desktop_wayland_pool(first, 1);
        if (fd < 0 || close(fd)) goto done;
    }
    ok = send(first, "z", 1, flags) == 1;
done:
    if (legacy >= 0) close(legacy);
    if (received >= 0) close(received);
    if (pool >= 0) close(pool);
    if (extra >= 0) close(extra);
    if (second >= 0) desktop_wayland_disconnect(second);
    desktop_wayland_disconnect(first);
    return ok;
}
