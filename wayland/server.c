#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "server.h"
#include "slots.h"
#include <errno.h>
#include <fcntl.h>
#include <stddef.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

enum {
    MAX_OBJECTS = 512, MAX_FDS = 16, MAX_CALLBACKS = 32, MAX_EDGE = 8192,
    MAX_POOL = 128 << 20, MAX_REQUEST = 4096, MAX_EVENT = 64,
    KEY_BURST_BYTES = 1536, KEY_WINDOW_MS = 250, INPUT_TIMEOUT_MS = 15000,
    INPUT_BATCH = KEY_BURST_BYTES / 24
};

enum kind {
    FREE, DISPLAY, REGISTRY, CALLBACK, COMPOSITOR, SURFACE, REGION, SHM, POOL,
    BUFFER, WM, ROLE, TOP, OUTPUT, CURSOR, SEAT, KEYBOARD, POINTER, FACTORY
};

static const struct {
    enum kind kind;
    const char *name;
    uint32_t version;
} globals[] = {
    {COMPOSITOR, "wl_compositor", 4},
    {SHM, "wl_shm", 1},
    {WM, "xdg_wm_base", 1},
    {OUTPUT, "wl_output", 3},
    {SEAT, "wl_seat", 1},
    {FACTORY, LX_FACTORY, 1}
};

struct pool {
    int fd;
    uint32_t size, refs;
    struct lx_target *target;
};

struct buffer {
    struct pool *pool;
    uint32_t offset, width, height, stride, format;
};

struct object {
    enum kind kind;
    uint32_t version;
    union {
        struct pool *pool;
        struct buffer buffer;
    };
};

struct session {
    const struct lx_output *output;
    int socket, passed[MAX_FDS];
    unsigned fds;
    struct object objects[MAX_OBJECTS];
    struct pool pools[MAX_FDS];
    uint32_t wm, surface, role, top, serial, configure, scale;
    uint32_t callbacks[MAX_CALLBACKS], count;
    uint32_t key_bytes, key_window, input_ping, input_started;
    unsigned input_rounds;
    uint32_t attached, cursor, keyboard, keymap, mods, locked;
    uint32_t pointer, entered, width, height, buttons, cursor_buffer;
    int leaving;
    uint8_t down[256];
    int focused, fullscreen, offered_fullscreen, resizing, redraw;
    uint32_t millihertz, requested_rate;
    uint64_t offered_size;
    struct buffer pending;
    int dirty, configured, mapped, closing, disconnected;
    uint32_t *pixels;
    size_t capacity;
};

static int accept_fds(struct session *s, struct msghdr *msg) {
    int bad = msg->msg_flags & (MSG_TRUNC | MSG_CTRUNC);
    for (struct cmsghdr *c = CMSG_FIRSTHDR(msg); c; c = CMSG_NXTHDR(msg,c)) {
        if (c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS || c->cmsg_len < CMSG_LEN(0)) {
            bad = 1;
            continue;
        }
        size_t len = c->cmsg_len - CMSG_LEN(0);
        if (len % sizeof(int)) bad = 1;
        for (size_t pos = 0; pos+sizeof(int) <= len; pos += sizeof(int)) {
            int fd;
            memcpy(&fd, (const unsigned char *)CMSG_DATA(c)+pos, sizeof fd);
            if (bad || s->fds == MAX_FDS || fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) {
                close(fd);
                bad = 1;
            } else s->passed[s->fds++] = fd;
        }
    }
    return !bad;
}

static int monotonic_ms(uint32_t *ms) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) return 0;
    *ms = (uint32_t)((uint64_t)t.tv_sec*1000+t.tv_nsec/1000000);
    return 1;
}

static int input_reply_ready(const struct session *s) {
    struct pollfd fd = {s->socket,POLLIN,0};
    for (;;) {
        uint32_t now;
        if (!monotonic_ms(&now)) return 0;
        uint32_t elapsed = now-s->input_started;
        if (elapsed >= INPUT_TIMEOUT_MS) return 0;
        int rc = poll(&fd,1,(int)(INPUT_TIMEOUT_MS-elapsed));
        if (rc < 0 && errno == EINTR) continue;
        return rc == 1 && (fd.revents & (POLLIN|POLLHUP));
    }
}

static int receive(struct session *s, void *data, size_t size) {
    size_t pos = 0;
    while (pos < size) {
        union {
            struct cmsghdr align;
            unsigned char bytes[CMSG_SPACE(MAX_FDS*sizeof(int))];
        } control;
        struct iovec iov = {.iov_base = (char *)data+pos, .iov_len = size-pos};
        struct msghdr msg = {
            .msg_iov = &iov, .msg_iovlen = 1,
            .msg_control = control.bytes, .msg_controllen = sizeof control.bytes
        };
        int flags = 0;
#ifdef MSG_CMSG_CLOEXEC
        flags = MSG_CMSG_CLOEXEC;
#endif
        if (s->input_rounds && !input_reply_ready(s)) return -1;
        ssize_t n = recvmsg(s->socket, &msg, flags);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && s->closing && (errno == ECONNRESET || errno == ENOTCONN) && !pos) return 0;
        if (n <= 0) return n == 0 && !pos ? 0 : -1;
        if (!accept_fds(s, &msg)) return -1;
        pos += n;
    }
    return 1;
}

static int send_event(struct session *s, uint32_t id, unsigned op, const uint32_t *data, size_t n, int fd) {
    if (n > MAX_EVENT) return 0;
    uint32_t message[MAX_EVENT+2] = {id, ((uint32_t)(2+n)<<18) | op};
    if (n) memcpy(message+2, data, n*4);
    size_t size = (n+2)*4, pos = 0;
    while (pos < size) {
        int flags = 0;
#ifdef MSG_NOSIGNAL
        flags = MSG_NOSIGNAL;
#endif
        struct iovec iov = {.iov_base = (char *)message+pos, .iov_len = size-pos};
        struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1};
        union {
            struct cmsghdr align;
            unsigned char bytes[CMSG_SPACE(sizeof(int))];
        } control;
        if (!pos && fd >= 0) {
            memset(&control,0,sizeof control);
            msg.msg_control = control.bytes;
            msg.msg_controllen = sizeof control.bytes;
            struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
            if (!c) return 0;
            c->cmsg_level = SOL_SOCKET;
            c->cmsg_type = SCM_RIGHTS;
            c->cmsg_len = CMSG_LEN(sizeof fd);
            memcpy(CMSG_DATA(c),&fd,sizeof fd);
        }
        ssize_t written = sendmsg(s->socket,&msg,flags);
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) {
            if (s->closing && written < 0 && (errno == ECONNRESET || errno == EPIPE || errno == ENOTCONN))
                s->disconnected = 1;
            return 0;
        }
        pos += written;
    }
    return 1;
}

static int emit(struct session *s, uint32_t id, unsigned op, const uint32_t *data, size_t n) {
    return send_event(s,id,op,data,n,-1);
}

static int value(struct session *s, uint32_t id, unsigned op, uint32_t v) {
    return emit(s, id, op, &v, 1);
}

static unsigned string(uint32_t *out, const char *text) {
    unsigned bytes = (unsigned)strlen(text)+1;
    out[0] = bytes;
    memcpy(out+1, text, bytes);
    return 1+(bytes+3)/4;
}

static int valid_string(const uint32_t *data, unsigned n) {
    if (!n || !data[0] || data[0] > 4*(n-1) || (data[0]+3)/4 != n-1) return 0;
    return memchr(data+1, 0, data[0]) == (const char *)(data+1)+data[0]-1;
}

static int is(const struct session *s, uint32_t id, enum kind type) {
    return id && id < MAX_OBJECTS && s->objects[id].kind == type;
}

static int create(struct session *s, uint32_t id, enum kind type, uint32_t version) {
    if (!is(s,id,FREE)) return 0;
    s->objects[id] = (struct object){.kind = type, .version = version};
    return 1;
}

static void unref(struct pool *pool) {
    if (!pool || --pool->refs) return;
    if (pool->target) atomic_store(&pool->target->stage,LX_RETIRED);
    else close(pool->fd);
}

static int destroy(struct session *s, uint32_t id) {
    struct object *obj = &s->objects[id];
    if (obj->kind == POOL) unref(obj->pool);
    if (obj->kind == BUFFER) {
        unref(obj->buffer.pool);
        if (id == s->attached) s->attached = 0;
        if (id == s->cursor_buffer) s->cursor_buffer = 0;
    }
    obj->kind = FREE;
    return value(s,1,1,id);
}

static int callback(struct session *s, uint32_t id, uint32_t data) {
    return value(s,id,0,data) && destroy(s,id);
}

static int has_factory(const struct session *s) {
    return s->output->targets && s->output->targets->slots;
}

static int announce(struct session *s, uint32_t id) {
    for (unsigned i = 0; i < sizeof globals / sizeof globals[0]; ++i) {
        if (globals[i].kind == SEAT && !s->output->key) continue;
        if (globals[i].kind == FACTORY && !has_factory(s)) continue;
        uint32_t p[MAX_EVENT] = {i+1};
        unsigned n = 1+string(p+1,globals[i].name);
        p[n++] = globals[i].version;
        if (!emit(s,id,0,p,n)) return 0;
    }
    return 1;
}

static int output_mode(struct session *s, uint32_t id) {
    uint32_t width = s->offered_size ? (uint32_t)(s->offered_size>>32) : s->output->width;
    uint32_t height = s->offered_size ? (uint32_t)s->offered_size : s->output->height;
    uint32_t mode[] = {3,width,height,s->millihertz};
    return emit(s,id,1,mode,4);
}

static int bind_global(struct session *s, uint32_t *p, unsigned n) {
    if (n < 5 || !p[0] || p[0] > sizeof globals / sizeof globals[0] ||
        !valid_string(p+1,n-3)) return 0;
    unsigned i = p[0]-1;
    uint32_t version = p[n-2], id = p[n-1];
    if (strcmp((char *)(p+2),globals[i].name) || !version || version > globals[i].version ||
        !create(s,id,globals[i].kind,version)) return 0;
    if (globals[i].kind == FACTORY) return has_factory(s);
    if (globals[i].kind == SEAT) return s->output->key && value(s,id,0,s->output->events >= 0 ? 3 : 2);
    if (globals[i].kind == SHM) return value(s,id,0,0) && value(s,id,0,1);
    if (globals[i].kind == OUTPUT) {
        uint32_t geom[MAX_EVENT] = {0};
        unsigned words = 5;
        words += string(geom+words,"linxnu");
        words += string(geom+words,"window");
        geom[words++] = 0;
        return emit(s,id,0,geom,words) && output_mode(s,id) &&
               (version < 2 || (value(s,id,3,1) && emit(s,id,2,NULL,0)));
    }
    return 1;
}

static int fits(int fd, uint32_t size) {
    struct stat st;
    return size && size <= MAX_POOL && fstat(fd,&st) == 0 && S_ISREG(st.st_mode) &&
           st.st_nlink == 0 && st.st_uid == geteuid() && st.st_size >= size &&
           st.st_size <= MAX_POOL;
}

static int add_pool(struct session *s, uint32_t id, uint32_t size) {
    if (!s->fds || !fits(s->passed[0],size) ||
        !s->output->allowed(s->output->context,s->passed[0])) return 0;
    for (unsigned i = 0; i < MAX_FDS; ++i) {
        if (s->pools[i].refs) continue;
        if (!create(s,id,POOL,1)) return 0;
        s->pools[i] = (struct pool){s->passed[0],size,1,NULL};
        s->objects[id].pool = s->pools+i;
        memmove(s->passed, s->passed+1, --s->fds*sizeof(int));
        return 1;
    }
    return 0;
}

static int register_image(struct session *s, uint32_t id, uint32_t slot) {
    if (!has_factory(s) || !slot || !is(s,id,FREE)) return 0;
    unsigned i = 0;
    while (i < MAX_FDS && s->pools[i].refs) ++i;
    if (i == MAX_FDS) return 0;
    struct lx_target *target = &s->output->targets->slots[(slot-1)%LX_SLOTS];
    if (atomic_load(&target->stage) != LX_OFFERED || target->token != slot ||
        !target->width || target->width > MAX_EDGE || !target->height || target->height > MAX_EDGE ||
        target->width*target->height > MAX_POOL/4 ||
        !lx_move(target,LX_OFFERED,LX_RENDER) || !create(s,id,BUFFER,1)) return 0;
    s->pools[i] = (struct pool){-1,0,1,target};
    s->objects[id].buffer = (struct buffer){s->pools+i,0,target->width,target->height,4*target->width,0};
    return 1;
}

static int buffer_request(struct session *s, uint32_t id, unsigned op, uint32_t *p, unsigned n) {
    struct pool *pool = s->objects[id].pool;
    if (op == 1 && !n) return destroy(s,id);
    if (op == 2 && n == 1 && p[0] > pool->size && fits(pool->fd,p[0])) {
        pool->size = p[0];
        return 1;
    }
    if (op || n != 6) return 0;
    uint32_t offset = p[1], w = p[2], h = p[3], stride = p[4], format = p[5];
    if (!w || !h || w > MAX_EDGE || h > MAX_EDGE || format > 1 || offset % 4 || stride % 4 ||
        stride < 4*w || stride > pool->size || offset > pool->size ||
        h > (pool->size-offset)/stride || !create(s,p[0],BUFFER,1)) return 0;
    ++pool->refs;
    s->objects[p[0]].buffer = (struct buffer){pool, offset, w, h, stride, format};
    return 1;
}

static int copy_pixels(struct session *s, const struct buffer *b) {
    size_t size = (size_t)b->width * b->height * 4;
    if (!fits(b->pool->fd,b->pool->size) || size > MAX_POOL) return 0;
    if (size > s->capacity) {
        uint32_t *pixels = realloc(s->pixels,size);
        if (!pixels) return 0;
        s->capacity = size;
        s->pixels = pixels;
    }
    size_t bytes = b->stride == b->width*4 ? size : b->width*4;
    for (size_t row = 0; row*bytes < size; ++row) {
        size_t pos = 0;
        while (pos < bytes) {
            ssize_t n = pread(b->pool->fd,(char *)s->pixels+row*bytes+pos,bytes-pos,
                              b->offset+row*b->stride+pos);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) return 0;
            pos += n;
        }
    }
    return 1;
}

static uint64_t requested(const struct session *s) {
    return s->output->targets ? atomic_load(&s->output->targets->extent) : 0;
}

static int configure(struct session *s) {
    if (s->configure) return 0;
    s->redraw = 0;
    uint32_t cfg[5] = {0};
    uint64_t prior_size = s->offered_size;
    s->offered_size = requested(s);
    s->offered_fullscreen = s->fullscreen;
    if (s->offered_size) {
        cfg[0] = (uint32_t)(s->offered_size>>32);
        cfg[1] = (uint32_t)s->offered_size;
    } else if (s->output->key) {
        cfg[0] = s->output->width;
        cfg[1] = s->output->height;
    }
    int changed = s->millihertz != s->requested_rate;
    s->resizing = changed && !s->resizing;
    if (changed) {
        s->millihertz = s->requested_rate;
        atomic_store(s->output->targets->millihertz,s->millihertz);
    }
    if (changed || (s->mapped && prior_size != s->offered_size)) {
        for (uint32_t id = 1; id < MAX_OBJECTS; ++id) {
            if (!is(s,id,OUTPUT)) continue;
            if (!output_mode(s,id) || (s->objects[id].version >= 2 && !emit(s,id,2,NULL,0))) return 0;
        }
    }
    unsigned words = 3;
    if (s->fullscreen) cfg[words++] = 2;
    if (s->resizing) cfg[words++] = 3;
    cfg[2] = (words-3)*4;
    s->configure = ++s->serial;
    return emit(s,s->top,0,cfg,words) && value(s,s->role,0,s->configure);
}

static int reconfigure(struct session *s) {
    if (s->closing || s->configure) return 1;
    if (s->offered_size != requested(s) || s->offered_fullscreen != s->fullscreen ||
        s->millihertz != s->requested_rate || s->resizing || s->redraw) return configure(s);
    return 1;
}

static int send_key(struct session *s, uint32_t ms, uint32_t code, int pressed) {
    if (!code || code > 767) return 0;
    uint32_t data[] = {++s->serial,ms,code,(uint32_t)pressed};
    return emit(s,s->keyboard,3,data,4);
}

static int keyboard(struct session *s, uint32_t ms) {
    if (!s->keyboard || s->closing) return 1;
    if (!s->focused) {
        uint32_t enter[] = {++s->serial,s->surface,0};
        uint32_t modifiers[] = {++s->serial,0,0,0,0};
        if (!emit(s,s->keyboard,1,enter,3) || !emit(s,s->keyboard,4,modifiers,5)) return 0;
        s->focused = 1;
    }
    if (s->output->events >= 0) return 1;
    uint32_t key = s->output->key(s->output->context);
    return !key || (send_key(s,ms,key,1) && send_key(s,ms,key,0));
}

enum {
    LX_LCTRL = 29, LX_LSHIFT = 42, LX_RSHIFT = 54, LX_LALT = 56, LX_CAPSLOCK = 58, LX_NUMLOCK = 69,
    LX_RCTRL = 97, LX_RALT = 100, LX_LMETA = 125, LX_RMETA = 126
};
enum {
    LX_SHIFT = 1, LX_CAPS = 2, LX_CTRL = 4, LX_ALT = 8, LX_NUM = 16, LX_META = 64
};

static int pointer_leave(struct session *s) {
    s->leaving = 0;
    s->buttons = 0;
    if (!s->entered) return 1;
    s->entered = 0;
    uint32_t leave[] = {++s->serial,s->surface};
    return emit(s,s->pointer,1,leave,2);
}

static int valid_position(uint32_t x, int32_t y) {
    return x < MAX_EDGE && y >= 0 && y < MAX_EDGE;
}

static int motion(struct session *s, uint32_t ms, uint32_t x, int32_t y) {
    if (x == LX_POINTER_LEAVE) {
        if (y) return 0;
        if (!s->buttons) return pointer_leave(s);
        s->leaving = 1;
        return 1;
    }
    if (!valid_position(x,y)) return 0;
    if (!s->pointer) return 1;
    if (x >= s->width) x = s->width-1;
    if ((uint32_t)y >= s->height) y = (int32_t)s->height-1;
    s->leaving = 0;
    if (!s->entered) {
        s->entered = ++s->serial;
        uint32_t enter[] = {s->entered,s->surface,x*256,(uint32_t)y*256};
        return emit(s,s->pointer,0,enter,4);
    }
    uint32_t position[] = {ms,x*256,(uint32_t)y*256};
    return emit(s,s->pointer,2,position,3);
}

static int button(struct session *s, uint32_t ms, uint32_t code, int pressed) {
    if (code < LX_BTN_LEFT || code > LX_BTN_MIDDLE || (pressed != 0 && pressed != 1)) return 0;
    uint32_t bit = 1u << (code-LX_BTN_LEFT);
    if (!s->entered || !!(s->buttons & bit) == pressed) return 1;
    s->buttons ^= bit;
    uint32_t data[] = {++s->serial,ms,code,(uint32_t)pressed};
    if (!emit(s,s->pointer,3,data,4)) return 0;
    return s->buttons || !s->leaving || pointer_leave(s);
}

static int scroll(struct session *s, uint32_t ms, uint32_t code, int32_t pixels) {
    if (code != LX_VERTICAL && code != LX_HORIZONTAL) return 0;
    if (!s->entered || !pixels) return 1;
    uint32_t axis[] = {ms,code == LX_HORIZONTAL,(uint32_t)pixels};
    return emit(s,s->pointer,4,axis,3);
}

static int input_sync(struct session *s) {
    s->input_ping = ++s->serial;
    return value(s,s->wm,0,s->input_ping);
}

static int input_event(struct session *s, struct lx_key_event key) {
    if (!key.type && !key.code && !key.value) return 1;
    if (key.type == LX_CLOSE && !key.code && !key.value) {
        if (s->closing) return 1;
        s->closing = 1;
        return emit(s,s->top,1,NULL,0);
    }
    if (key.type == LX_RESIZE) {
        if ((key.code || key.value) && !lx_request_size(s->output->targets,key.code,(uint32_t)key.value))
            return 0;
        return reconfigure(s);
    }
    if (key.type == LX_REDRAW) {
        if (key.code || key.value) return 0;
        s->redraw = 1;
        return reconfigure(s);
    }
    if (key.type == LX_REFRESH) {
        if (key.code || key.value < 1000 || key.value > 120000 || !s->output->targets ||
            !s->output->targets->millihertz) return 0;
        s->requested_rate = (uint32_t)key.value;
        return reconfigure(s);
    }
    uint32_t ms = (uint32_t)key.seconds*1000+(uint32_t)key.microseconds/1000;
    if (key.type == LX_ABSOLUTE) return motion(s,ms,key.code,key.value);
    if (key.type == LX_AXIS) return scroll(s,ms,key.code,key.value);
    if (key.type != LX_KEY || !key.code) return 0;
    if (key.code >= sizeof s->down) return button(s,ms,key.code,key.value);
    if (key.value < 0 || key.value > 2) return 0;
    if (!s->focused || key.value == 2 || s->down[key.code] == key.value) return 1;
    if (!send_key(s,ms,key.code,key.value)) return 0;
    uint8_t *down = s->down;
    down[key.code] = (uint8_t)key.value;
    uint32_t depressed = 0, locked = s->locked;
    if (down[LX_LSHIFT] || down[LX_RSHIFT]) depressed |= LX_SHIFT;
    if (down[LX_LCTRL] || down[LX_RCTRL]) depressed |= LX_CTRL;
    if (down[LX_LALT] || down[LX_RALT]) depressed |= LX_ALT;
    if (down[LX_LMETA] || down[LX_RMETA]) depressed |= LX_META;
    if (key.value && key.code == LX_CAPSLOCK) locked ^= LX_CAPS;
    if (key.value && key.code == LX_NUMLOCK) locked ^= LX_NUM;
    int changed = depressed != s->mods || locked != s->locked;
    if (changed) {
        s->mods = depressed;
        s->locked = locked;
        uint32_t modifiers[] = {++s->serial,depressed,0,locked,0};
        if (!emit(s,s->keyboard,4,modifiers,5)) return 0;
    }
#ifdef LINXNU_WINIT
    if (!s->key_bytes || ms-s->key_window >= KEY_WINDOW_MS) {
        s->key_window = ms;
        s->key_bytes = 0;
    }
    if (s->key_bytes < KEY_BURST_BYTES) s->key_bytes += changed ? 52 : 24;
    if (!key.value && s->key_bytes >= KEY_BURST_BYTES && !memchr(down,1,sizeof s->down)) {
        if (!monotonic_ms(&s->input_started)) return 0;
        s->key_bytes = 0;
        s->input_rounds = 2;
        return input_sync(s);
    }
#endif
    return 1;
}

static int pending_input(struct session *s) {
    struct lx_key_event latest = {0};
    for (unsigned i = 0; i < INPUT_BATCH; ++i) {
        struct lx_key_event key;
        struct iovec io = {&key,sizeof key};
        struct msghdr message = {.msg_iov=&io,.msg_iovlen=1};
        ssize_t size;
        do size = recvmsg(s->output->events,&message,MSG_DONTWAIT); while (size < 0 && errno == EINTR);
        if (size < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;
        int valid = size == sizeof key && !(message.msg_flags & (MSG_TRUNC | MSG_CTRUNC)) &&
                    key.seconds >= 0 && key.microseconds >= 0 && key.microseconds < 1000000;
        if (valid && key.type == LX_ABSOLUTE && s->entered && !s->leaving && valid_position(key.code,key.value)) {
            latest = key;
            continue;
        }
        if (latest.type && !input_event(s,latest)) return 0;
        latest.type = 0;
        if (!valid || !input_event(s,key)) return 0;
        if (s->input_rounds || s->closing) return 1;
        int pointer = key.type == LX_ABSOLUTE || key.type == LX_AXIS ||
                      (key.type == LX_KEY && key.code >= sizeof s->down);
        if (!pointer && !memchr(s->down,1,sizeof s->down)) return 1;
    }
    return !latest.type || input_event(s,latest);
}

static int wait_ready(struct session *s) {
    if (s->input_rounds || !s->mapped || (!s->focused && !s->pointer) || s->closing || s->output->events < 0) return 1;
    struct pollfd fds[] = {{s->socket,POLLIN,0},{s->output->events,POLLIN,0}};
    for (;;) {
        int n = poll(fds,2,-1);
        if (n < 0 && errno == EINTR) continue;
        if (n < 1 || fds[1].revents & (POLLERR|POLLNVAL)) return 0;
        if ((fds[1].revents & POLLIN) && !pending_input(s)) return 0;
        if (fds[0].revents || s->input_rounds || s->closing) return 1;
        if (fds[1].revents & POLLHUP) return 0;
    }
}

static int commit(struct session *s) {
    if (!s->top) return 0;
    if (!s->configured) {
        if (s->pending.pool) return 0;
        s->dirty = 0;
        return configure(s);
    }
    if (s->dirty) {
        s->dirty = 0;
        struct buffer *b = &s->pending;
        if (!b->pool) {
            if (!pointer_leave(s)) return 0;
            if (s->focused) {
                uint32_t leave[] = {++s->serial,s->surface};
                if (!emit(s,s->keyboard,2,leave,2)) return 0;
                s->focused = 0;
                memset(s->down,0,sizeof s->down);
                s->key_bytes = s->mods = s->locked = 0;
            }
            s->configured = s->mapped = 0;
            return 1;
        }
        if (b->width % s->scale || b->height % s->scale) return 0;
        struct lx_target *target = b->pool->target;
        if (target) {
            if (!s->attached || !lx_move(target,LX_SUBMITTED,LX_READING)) return 0;
        } else if (!copy_pixels(s,b)) return 0;
        struct lx_frame frame = {target ? NULL : s->pixels,b->width,b->height,b->format,s->scale,
                                 target ? (target->token-1)%LX_SLOTS+1 : 0};
        int result = s->closing ? 0 : s->output->present(s->output->context,&frame);
        if (result < 0 || (target && !lx_move(target,LX_READING,LX_RELEASED))) return 0;
        if (s->attached && !emit(s,s->attached,0,NULL,0)) return 0;
        unref(b->pool);
        b->pool = NULL;
        s->attached = 0;
        s->width = b->width/s->scale;
        s->height = b->height/s->scale;
        s->mapped = 1;
        if (result > 0) {
            if (!emit(s,s->top,1,NULL,0)) return 0;
            s->closing = 1;
        }
    }
    if (s->mapped) {
        uint32_t ms;
        if (s->output->timestamp) ms = s->output->timestamp(s->output->context);
        else if (!monotonic_ms(&ms)) return 0;
        if (!reconfigure(s)) return 0;
        if (!keyboard(s,ms)) return 0;
        for (uint32_t i = 0; i < s->count; ++i)
            if (!callback(s,s->callbacks[i],ms)) return 0;
        s->count = 0;
    }
    return 1;
}

static int surface_request(struct session *s, unsigned op, uint32_t *p, unsigned n) {
    uint32_t id = s->surface, ver = s->objects[id].version;
    if (!op && !n && !s->role) {
        for (uint32_t i = 0; i < s->count; ++i)
            if (!destroy(s,s->callbacks[i])) return 0;
        s->count = s->surface = s->attached = s->dirty = 0;
        unref(s->pending.pool);
        s->pending.pool = NULL;
        return destroy(s,id);
    }
    if (op == 1 && n == 3 && !p[1] && !p[2]) {
        if (p[0] && (!s->configured || !is(s,p[0],BUFFER))) return 0;
        unref(s->pending.pool);
        s->pending.pool = NULL;
        s->attached = p[0];
        s->dirty = 1;
        if (p[0]) {
            s->pending = s->objects[p[0]].buffer;
            ++s->pending.pool->refs;
        }
        return 1;
    }
    if ((op == 2 || (op == 9 && ver >= 4)) && n == 4) return 1;
    if (op == 3 && n == 1 && s->count < MAX_CALLBACKS && create(s,p[0],CALLBACK,1)) {
        s->callbacks[s->count++] = p[0];
        return 1;
    }
    if ((op == 4 || op == 5) && n == 1) return !p[0] || is(s,p[0],REGION);
    if (op == 6 && !n) return commit(s);
    if (op == 7 && ver >= 2 && n == 1 && !p[0]) return 1;
    if (op == 8 && ver >= 3 && n == 1 && p[0] && p[0] <= 8) {
        s->scale = p[0];
        return 1;
    }
    return 0;
}

static int xdg_request(struct session *s, uint32_t id, unsigned op, uint32_t *p, unsigned n) {
    if (is(s,id,WM)) {
        if (id == s->wm && op == 3 && n == 1 && s->input_rounds && p[0] == s->input_ping) {
            --s->input_rounds;
            return !s->input_rounds || input_sync(s);
        }
        if (!op && !n && s->wm != id) return destroy(s,id);
        if (op == 2 && n == 2 && !s->role && s->surface && s->pointer && !s->count && !s->dirty &&
            !s->cursor_buffer && is(s,p[1],CURSOR)) {
            s->cursor = s->surface;
            s->surface = p[1];
            s->scale = 1;
            s->objects[s->cursor].kind = CURSOR;
            s->objects[s->surface].kind = SURFACE;
        }
        if (op == 2 && n == 2 && !s->role && is(s,p[1],SURFACE) && create(s,p[0],ROLE,1)) {
            s->wm = id;
            s->role = p[0];
            return 1;
        }
    } else if (is(s,id,ROLE)) {
        if (!op && !n && !s->top) {
            s->input_rounds = s->key_bytes = s->wm = s->role = 0;
            return destroy(s,id);
        }
        if (op == 1 && n == 1 && !s->top && create(s,p[0],TOP,1)) {
            s->top = p[0];
            return 1;
        }
        if (op == 3 && n == 4 && s->top && (int32_t)p[2] > 0 && (int32_t)p[3] > 0) return 1;
        if (op == 4 && n == 1 && s->configure && s->configure == p[0]) {
            s->configure = 0;
            s->configured = 1;
            return 1;
        }
    } else if (is(s,id,TOP)) {
        if (!op && !n) {
            s->entered = s->buttons = 0;
            s->leaving = 0;
            s->focused = s->fullscreen = 0;
            s->mapped = s->configured = 0;
            s->configure = s->top = s->attached = 0;
            unref(s->pending.pool);
            s->pending.pool = NULL;
            return destroy(s,id);
        }
        if (op == 1 && n == 1 && !p[0]) return 1;
        if ((op == 2 || op == 3) && valid_string(p,n)) return 1;
        if ((op == 7 || op == 8) && n == 2 && (int32_t)p[0] >= 0 && (int32_t)p[1] >= 0) return 1;
        if ((op == 9 || op == 10 || op == 13) && !n) return 1;
        if ((op == 11 && n == 1 && (!p[0] || is(s,p[0],OUTPUT))) || (op == 12 && !n)) {
            if (!s->output->key) return 1;
            s->fullscreen = op == 11;
            if (s->output->fullscreen) s->output->fullscreen(s->output->context,s->fullscreen);
            return !s->configured || s->configure || configure(s);
        }
    }
    return 0;
}

static int request(struct session *s, uint32_t id, unsigned op, uint32_t *p, unsigned n) {
    if (!id || id >= MAX_OBJECTS) return 0;
    struct object *o = &s->objects[id];
    switch (o->kind) {
    case DISPLAY:
        if (!op && n == 1 && create(s,p[0],CALLBACK,1)) return callback(s,p[0],++s->serial);
        if (op == 1 && n == 1 && create(s,p[0],REGISTRY,1)) return announce(s,p[0]);
        break;
    case REGISTRY:
        if (!op) return bind_global(s,p,n);
        break;
    case COMPOSITOR:
        if (!op && n == 1 && !s->surface && create(s,p[0],SURFACE,o->version)) {
            s->surface = p[0];
            s->scale = 1;
            return 1;
        }
        if (!op && n == 1 && s->output->key && s->surface && (s->top || s->pointer) &&
            !s->cursor && create(s,p[0],CURSOR,o->version)) {
            s->cursor = p[0];
            return 1;
        }
        if (op == 1 && n == 1) return create(s,p[0],REGION,1);
        break;
    case SEAT:
        if (!op && n == 1 && s->output->events >= 0 && !s->pointer && create(s,p[0],POINTER,1)) {
            s->pointer = p[0];
            return 1;
        }
        if (op == 1 && n == 1 && !s->keyboard && create(s,p[0],KEYBOARD,1)) {
            s->keyboard = p[0];
            uint32_t map[] = {s->keymap ? 1u : 0u,s->keymap};
            return send_event(s,s->keyboard,0,map,2,s->output->keymap);
        }
        break;
    case POINTER:
        if (!op && n == 4 && (!p[1] || is(s,p[1],CURSOR))) return 1;
        break;
    case CURSOR:
        if (!op && !n) {
            s->cursor = s->cursor_buffer = 0;
            return destroy(s,id);
        }
        if (!s->pointer) break;
        if (op == 1 && n == 3 && !p[1] && !p[2]) {
            if (p[0] && (!is(s,p[0],BUFFER) || s->objects[p[0]].buffer.pool->target)) return 0;
            s->cursor_buffer = p[0];
            return 1;
        }
        if ((op == 2 || (op == 9 && o->version >= 4)) && n == 4) return 1;
        if (op == 6 && !n) {
            if (s->cursor_buffer && !emit(s,s->cursor_buffer,0,NULL,0)) return 0;
            s->cursor_buffer = 0;
            return 1;
        }
        if (op == 8 && o->version >= 3 && n == 1 && p[0] && p[0] <= 8) return 1;
        break;
    case REGION:
        if (!op && !n) return destroy(s,id);
        if ((op == 1 || op == 2) && n == 4) return 1;
        break;
    case FACTORY:
        if (!op && !n) return destroy(s,id);
        if (op == 1 && n == 2) return register_image(s,p[0],p[1]);
        break;
    case SHM:
        if (!op && n == 2) return add_pool(s,p[0],p[1]);
        break;
    case POOL:
        return buffer_request(s,id,op,p,n);
    case BUFFER:
        if (!op && !n) {
            if (o->buffer.pool->target && s->attached == id) return 0;
            return destroy(s,id);
        }
        break;
    case SURFACE:
        return surface_request(s,op,p,n);
    case WM: case ROLE: case TOP:
        return xdg_request(s,id,op,p,n);
    case OUTPUT:
        if (!op && !n && o->version >= 3) return destroy(s,id);
        break;
    default:
        break;
    }
    return 0;
}

static int session(struct session *s) {
    if (!create(s,1,DISPLAY,1)) return -1;
    const char *reason = "Invalid or unsupported Wayland request";
    uint32_t header[2] = {0};
    for (;;) {
        uint32_t data[MAX_REQUEST/4];
        header[0] = header[1] = 0;
        if (!wait_ready(s)) {
            reason = "Invalid input datagram or Wayland socket failure";
            break;
        }
        int ok = receive(s,header,sizeof header);
        if (!ok && !s->fds) return 0;
        if (ok != 1) {
            reason = "Incomplete Wayland header or descriptors";
            break;
        }
        unsigned size = header[1]>>16;
        if (size < 8 || size % 4 || size > MAX_REQUEST || receive(s,data,size-8) != 1) break;
        if (!request(s,header[0],header[1]&65535,data,size/4-2)) {
            if (is(s,header[0],POINTER)) reason = "Invalid or unsupported wl_pointer request";
            if (is(s,header[0],CURSOR)) reason = "Invalid or unsupported cursor surface request";
            break;
        }
    }
    if (s->disconnected) return 0;
    fprintf(stderr,"%s, object %u opcode %u size %u pending fds %u closing %d errno %d\n",
            reason,header[0],header[1]&65535,header[1]>>16,s->fds,s->closing,errno);
    uint32_t error[MAX_EVENT] = {1,1};
    unsigned count = 2+string(error+2,reason);
    emit(s,1,0,error,count);
    return -1;
}

int lx_serve(int fd, const struct lx_output *output) {
    if (!output || !output->present || !output->allowed || !output->width || !output->height ||
        output->width > MAX_EDGE || output->height > MAX_EDGE || output->millihertz > 240000 ||
        !lx_unnamed_socket(fd,SOCK_STREAM)) return -1;
#ifdef SO_NOSIGPIPE
    int on = 1;
    if (setsockopt(fd,SOL_SOCKET,SO_NOSIGPIPE,&on,sizeof on)) return -1;
#endif
    uint32_t keymap = 0;
    if (output->key) {
        struct stat st;
        if (fstat(output->keymap,&st) || st.st_uid != geteuid() ||
            st.st_nlink || !S_ISREG(st.st_mode)) return -1;
        if (output->events >= 0) {
            char end, start[10];
            if (st.st_size < 32 || st.st_size > 1<<20 || !lx_unnamed_socket(output->events,SOCK_DGRAM) ||
                pread(output->keymap,&end,1,st.st_size-1) != 1 || end ||
                pread(output->keymap,start,sizeof start,0) != sizeof start ||
                memcmp(start,"xkb_keymap",sizeof start)) return -1;
#ifdef F_GET_SEALS
            int seals = fcntl(output->keymap,F_GET_SEALS);
            int required = F_SEAL_SEAL|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_WRITE;
            if (seals < 0 || (seals & required) != required) return -1;
#endif
            keymap = (uint32_t)st.st_size;
        } else if (st.st_size) return -1;
    }
    struct session *s = calloc(1,sizeof *s);
    if (!s) return -1;
    s->socket = fd;
    s->output = output;
    s->millihertz = s->requested_rate = output->millihertz;
    s->keymap = keymap;
    int result = session(s);
    for (unsigned i = 0; i < s->fds; ++i) close(s->passed[i]);
    for (unsigned i = 0; i < MAX_FDS; ++i) {
        struct pool *pool = s->pools+i;
        if (!pool->refs) continue;
        if (pool->target) atomic_store(&pool->target->stage,LX_RETIRED);
        else close(pool->fd);
    }
    free(s->pixels);
    free(s);
    return result;
}
