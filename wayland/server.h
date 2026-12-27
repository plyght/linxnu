#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>

struct lx_frame {
    const uint32_t *pixels;
    uint32_t width, height, format, scale, image;
};

enum {
    LX_KEY = 1, LX_AXIS = 2, LX_ABSOLUTE = 3, LX_CLOSE = 4, LX_RESIZE = 5,
    LX_HORIZONTAL = 6, LX_REFRESH = 7, LX_VERTICAL = 8, LX_REDRAW = 9, LX_POINTER_LEAVE = UINT16_MAX,
    LX_BTN_LEFT = 272, LX_BTN_RIGHT = 273, LX_BTN_MIDDLE = 274
};

struct lx_key_event {
    int64_t seconds, microseconds;
    uint16_t type, code;
    int32_t value;
};

struct lx_output {
    uint32_t width, height, millihertz;
    void *context;
    int (*allowed)(void *, int);
    int (*present)(void *, const struct lx_frame *);
    uint32_t (*timestamp)(void *);
    uint32_t (*key)(void *);
    void (*fullscreen)(void *, int);
    int keymap;
    struct lx_exchange *targets;
    int events;
};

int lx_serve(int, const struct lx_output *);
static inline int lx_unnamed_address(const struct sockaddr_un *addr, socklen_t len) {
    if (addr->sun_family != AF_UNIX) return 0;
#ifdef __APPLE__
    static const char empty[sizeof(struct sockaddr)-offsetof(struct sockaddr_un,sun_path)];
    if (len == sizeof(struct sockaddr)) return !memcmp(addr->sun_path,empty,sizeof empty);
#endif
    return len == offsetof(struct sockaddr_un,sun_path);
}

static inline int lx_unnamed_socket(int fd, int expected) {
    int type;
    socklen_t size = sizeof type;
    if (getsockopt(fd,SOL_SOCKET,SO_TYPE,&type,&size) || type != expected) return 0;
    struct sockaddr_un addr;
    socklen_t len = sizeof addr;
    if (getpeername(fd,(struct sockaddr *)&addr,&len) || !lx_unnamed_address(&addr,len)) return 0;
    len = sizeof addr;
    return !getsockname(fd,(struct sockaddr *)&addr,&len) && lx_unnamed_address(&addr,len);
}
int lx_run(const struct lx_output *, const char *);
