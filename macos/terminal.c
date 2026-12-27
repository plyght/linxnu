#include "session.h"
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <sys/ioctl.h>
#include <termios.h>
#include <unistd.h>

struct linux_termios {
    uint32_t input, output, control, local;
    uint8_t line, cc[19];
    uint32_t ispeed, ospeed;
};

_Static_assert(sizeof(struct linux_termios) == 44, "Linux AArch64 termios2");

int terminal_start(int fd) {
    struct termios mode;
    if (getpid() != getsid(0) || tcgetpgrp(fd) != getpid() || tcgetattr(fd, &mode)) return 0;
    mode.c_iflag |= ICRNL;
    mode.c_oflag |= OPOST | ONLCR;
    mode.c_lflag |= ISIG | ICANON | ECHO | ECHOE;
    mode.c_cc[VINTR] = 3;
    mode.c_cc[VERASE] = 127;
    mode.c_cc[VEOF] = 4;
    mode.c_cc[VQUIT] = mode.c_cc[VSUSP] = _POSIX_VDISABLE;
#ifdef VDSUSP
    mode.c_cc[VDSUSP] = _POSIX_VDISABLE;
#endif
#ifdef VSTATUS
    mode.c_cc[VSTATUS] = _POSIX_VDISABLE;
#endif
    sigset_t unblocked;
    sigemptyset(&unblocked);
    sigaddset(&unblocked, SIGINT);
    sigaddset(&unblocked, SIGHUP);
    sigaddset(&unblocked, SIGWINCH);
    return !cfsetispeed(&mode, B38400) && !cfsetospeed(&mode, B38400) &&
           !tcsetattr(fd, TCSANOW, &mode) && signal(SIGINT, SIG_IGN) != SIG_ERR &&
           signal(SIGTTOU, SIG_IGN) != SIG_ERR && signal(SIGHUP, SIG_DFL) != SIG_ERR &&
           !sigprocmask(SIG_UNBLOCK, &unblocked, NULL);
}

struct terminal_flag { uint32_t guest; tcflag_t host; };

static void terminal_flags(tcflag_t *host, uint32_t *guest, const struct terminal_flag *flags, int get) {
    for (; flags->guest; ++flags) {
        if (get) {
            if (*host & flags->host) *guest |= flags->guest;
        } else if (*guest & flags->guest) *host |= flags->host;
        else *host &= ~flags->host;
    }
}

static long terminal_attributes(int fd, slot request, slot address, range_fn check) {
    static const struct terminal_flag input[] = {
        {1, IGNBRK}, {2, BRKINT}, {4, IGNPAR}, {8, PARMRK}, {16, INPCK}, {32, ISTRIP},
        {64, INLCR}, {128, IGNCR}, {256, ICRNL}, {1024, IXON}, {2048, IXANY},
        {4096, IXOFF}, {8192, IMAXBEL}, {16384, IUTF8}, {0, 0}
    };
    static const struct terminal_flag output[] = {{1, OPOST}, {4, ONLCR}, {0, 0}};
    static const struct terminal_flag local[] = {
        {1, ISIG}, {2, ICANON}, {8, ECHO}, {16, ECHOE}, {32, ECHOK}, {64, ECHONL},
        {128, NOFLSH}, {512, ECHOCTL}, {1024, ECHOPRT}, {2048, ECHOKE}, {32768, IEXTEN}, {0, 0}
    };
    static const int chars[] = {
        VINTR, -1, VERASE, VKILL, VEOF, VTIME, VMIN, -1, VSTART, VSTOP,
        -1, VEOL, VREPRINT, VDISCARD, VWERASE, VLNEXT, VEOL2
    };
    static const int actions[] = {TCSANOW, TCSADRAIN, TCSAFLUSH};
    int get = request == 0x5401 || request == 0x802c542a;
    int extended = request > 0xffff;
    size_t size = extended ? sizeof(struct linux_termios) : offsetof(struct linux_termios, ispeed);
    if (!check(address, size, get)) return -14;
    struct termios host;
    if (tcgetattr(fd, &host)) return -5;
    enum { LINE_SPEED = 38400, LINUX_CS8_CREAD = 0xb0, LINUX_B38400 = 15 };
    struct linux_termios guest = {
        .control = LINUX_CS8_CREAD | LINUX_B38400, .ispeed = LINE_SPEED, .ospeed = LINE_SPEED
    };
    if (!get) {
        memcpy(&guest, (void *)address, size);
        if (guest.line || guest.cc[1] || guest.cc[10]) return -22;
        if (guest.control != (LINUX_CS8_CREAD | LINUX_B38400) &&
            (extended || guest.control != (LINUX_CS8_CREAD | LINE_SPEED))) return -22;
    }
    terminal_flags(&host.c_iflag, &guest.input, input, get);
    terminal_flags(&host.c_oflag, &guest.output, output, get);
    terminal_flags(&host.c_lflag, &guest.local, local, get);
    for (unsigned i = 0; i < sizeof chars / sizeof *chars; ++i) {
        int j = chars[i];
        if (j < 0) continue;
        int special = j != VMIN && j != VTIME;
        if (get) guest.cc[i] = special && host.c_cc[j] == _POSIX_VDISABLE ? 0 : host.c_cc[j];
        else host.c_cc[j] = special && !guest.cc[i] ? _POSIX_VDISABLE : guest.cc[i];
    }
    if (get) {
        memcpy((void *)address, &guest, size);
        return 0;
    }
    slot action = request - (extended ? 0x402c542b : 0x5402);
    if (action >= sizeof actions / sizeof *actions) return -25;
    return tcsetattr(fd, actions[action], &host) ? -22 : 0;
}

long terminal_control(int fd, slot request, slot address, range_fn check, pid_t session) {
    switch (request) {
    case 0x5401: case 0x5402: case 0x5403: case 0x5404:
    case 0x802c542a: case 0x402c542b: case 0x402c542c: case 0x402c542d:
        return terminal_attributes(fd, request, address, check);
    case 0x540f: case 0x5410: {
        int32_t group;
        if (!check(address, sizeof group, request == 0x540f)) return -14;
        if (request == 0x540f) {
            group = tcgetpgrp(fd);
            if (group < 0) return -25;
            memcpy((void *)address, &group, sizeof group);
            return 0;
        }
        memcpy(&group, (void *)address, sizeof group);
        if (group <= 0 || getsid(group) != session || getpgid(group) != group) return -1;
        return tcsetpgrp(fd, group) ? -1 : 0;
    }
    case 0x5413: {
        struct winsize size;
        if (!check(address, 8, 1)) return -14;
        if (ioctl(fd, TIOCGWINSZ, &size)) return -25;
        uint16_t dimensions[] = {size.ws_row, size.ws_col, size.ws_xpixel, size.ws_ypixel};
        memcpy((void *)address, dimensions, sizeof dimensions);
        return 0;
    }
    default: return -25;
    }
}

long terminal_group(slot pid, slot group, pid_t session) {
    if (pid > INT_MAX || group > INT_MAX) return -22;
    if (getsid((pid_t)pid) != session || (group && getsid((pid_t)group) != session)) return -1;
    return setpgid((pid_t)pid, (pid_t)group) ? -1 : 0;
}

long terminal_select(int fd, const slot *r, range_fn check) {
    if (r[0] != 1) return -38;
    static const short interests[] = {POLLIN, POLLOUT, POLLPRI};
    static const short ready[] = {POLLIN | POLLHUP | POLLERR, POLLOUT | POLLERR, POLLPRI};
    short events = 0;
    for (int i = 0; i < 3; ++i) {
        if (!r[i + 1]) continue;
        slot mask;
        if (!check(r[i + 1], sizeof mask, 1)) return -14;
        memcpy(&mask, (void *)r[i + 1], sizeof mask);
        if (mask & 1) events |= interests[i];
    }
    int timeout = -1;
    if (r[4]) {
        int64_t ts[2];
        if (!check(r[4], sizeof ts, 0)) return -14;
        memcpy(ts, (void *)r[4], sizeof ts);
        if (ts[0] < 0 || ts[0] > 2147482 || ts[1] < 0 || ts[1] >= 1000000000) return -22;
        timeout = (int)(ts[0] * 1000 + (ts[1] + 999999) / 1000000);
    }
    if (r[5]) {
        slot sig[2], mask;
        if (!check(r[5], sizeof sig, 0)) return -14;
        memcpy(sig, (void *)r[5], sizeof sig);
        if (sig[0]) {
            if (sig[1] != sizeof mask) return -22;
            if (!check(sig[0], sizeof mask, 0)) return -14;
            memcpy(&mask, (void *)sig[0], sizeof mask);
            if (mask) return -38;
        }
    }
    struct pollfd p = {fd, events, 0};
    if (poll(&p, events != 0, timeout) < 0) return errno == EINTR ? -4 : -5;
    if (p.revents & POLLNVAL) return -9;
    long count = 0;
    for (int i = 0; i < 3; ++i) {
        if (!r[i + 1]) continue;
        slot mask = (events & interests[i]) && (p.revents & ready[i]);
        memcpy((void *)r[i + 1], &mask, sizeof mask);
        count += (long)mask;
    }
    return count;
}
