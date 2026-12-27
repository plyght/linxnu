#ifdef __APPLE__
#include <sys/mount.h>
#endif
#ifdef LINXNU_QT
#include <stdio.h>
#include "../core/host.h"
#include "../wayland/pool.h"
#include "../wayland/server.h"
#endif
#if defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
static int pool_socket = -1;
#endif

enum {
    PAGE_SIZE_GUEST = 16384, MAX_BUFFER = 128 << 20, BACKING_LIMIT = 256 << 20,
    MAX_MAPS = 128, MAX_RIGHTS = 16, MAX_TICKETS = 64, MAP_LIMIT = 512 << 20
};

struct mapped_file {
    struct object *owner;
    word base, span, start, length, offset;
    int access, shared;
    unsigned char *pages;
};

struct linux_message {
    word name;
    uint32_t name_length, reserved;
    word vec, count, control, bytes;
    uint32_t flags, pad;
};

struct linux_ancillary {
    word length;
    int level, type;
};

struct rights {
    int count, fd[MAX_RIGHTS];
    word token[MAX_RIGHTS];
};

union control_buffer {
    struct cmsghdr header;
    unsigned char data[CMSG_SPACE(MAX_RIGHTS * sizeof(int))];
};

_Static_assert(sizeof(struct linux_message) == 56 && sizeof(struct linux_ancillary) == 16,
               "AArch64 message");

static struct mapped_file maps[MAX_MAPS];
static word backing_bytes, mapped_bytes;
static int keymap = -1, connected;
enum purpose { DISPLAY_BUFFER, CLIENT_POOL, CLIENT_KEYMAP };
enum { FILE_IMPORT = 1, FRAME_IMPORT = 2 };

struct ticket {
    int pin;
    enum purpose purpose;
    word client, size;
    int source;
};

struct client {
    word id;
    int socket, open;
};

static struct ticket tickets[MAX_TICKETS];
static struct client clients[MAX_TICKETS];
static int ticket_count;
static word client_serial, pending_bytes;
static pthread_mutex_t ticket_lock = PTHREAD_MUTEX_INITIALIZER;

#ifdef LINXNU_WINIT
struct upload_map {
    word start, length, span, peer;
    int fd, used;
};
static struct upload_map uploads[MAX_MAPS];
static pthread_mutex_t delivery_lock = PTHREAD_MUTEX_INITIALIZER;
enum { MAX_DELIVERIES = 8 };
enum delivery_action { DRAIN, PRESENT, SIGNALED };
struct held_reply {
    int fd;
    size_t length;
    unsigned char bytes[4096];
};
struct delivery {
    word peer;
    void *task;
    int (*ready)(void *);
    int (*finish)(void *);
    int buffer;
    struct held_reply *reply;
};
static struct {
    struct delivery items[MAX_DELIVERIES];
    unsigned count, peak, pressure, retired, pending;
    unsigned buffered, sent, callbacks, disconnected;
} delivery;

static void send_held(struct held_reply *reply, int ok) {
    if (!reply) return;
    size_t offset = 0;
    unsigned retries = 0;
    while (ok && offset < reply->length) {
        ssize_t n = send(reply->fd, reply->bytes + offset, reply->length - offset, MSG_DONTWAIT | send_flags());
        if (n < 0 && retries++ < 4) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                struct pollfd socket = {reply->fd, POLLOUT, 0};
                if (poll(&socket, 1, 0) == 1 && socket.revents == POLLOUT) continue;
            }
        }
        if (n <= 0) {
            ++delivery.disconnected;
            ok = 0;
            break;
        }
        offset += (size_t)n;
    }
    if (offset == reply->length) ++delivery.sent;
    if (!ok) shutdown(reply->fd, SHUT_RDWR);
    close(reply->fd);
    free(reply);
}

static int finish_deliveries(word peer, enum delivery_action action) {
    int ok = 1;
    unsigned keep = 0;
    for (unsigned i = 0; i < delivery.count; ++i) {
        struct delivery item = delivery.items[i];
        int selected = !peer || peer == item.peer;
        int failed = 0;
        for (unsigned j = 0; j < keep; ++j) {
            if (delivery.items[j].peer != item.peer) continue;
            if (!delivery.items[j].task) failed = 1;
            if (action != DRAIN) selected = 0;
        }
        if (failed && item.reply) {
            send_held(item.reply, 0);
            item.reply = NULL;
        }
        if (action == SIGNALED && !item.buffer) selected = 0;
        if (action != DRAIN && item.task) {
            if (!selected || !item.ready(item.task)) {
                if (action == PRESENT) ++delivery.pending;
                selected = 0;
            }
        }
        if (selected) {
            int success = item.task && item.finish(item.task);
            send_held(item.reply, success);
            if (success) {
                if (action == PRESENT) ++delivery.retired;
                if (action == SIGNALED) ++delivery.callbacks;
                continue;
            }
            item.reply = NULL;
            item.task = NULL;
            ok = 0;
        }
        delivery.items[keep++] = item;
    }
    delivery.count = keep;
    return ok;
}

static int defer_delivery(word peer, void *task, int (*ready)(void *), int (*finish)(void *), int buffer) {
    if (!peer || !task || !ready || !finish) return 0;
    pthread_mutex_lock(&delivery_lock);
    int ok = 1;
    for (unsigned i = 0; i < delivery.count; ++i)
        if (!delivery.items[i].task || delivery.items[i].task == task) ok = 0;
    if (ok && delivery.count == MAX_DELIVERIES) {
        ++delivery.pressure;
        ok = finish_deliveries(delivery.items[0].peer, DRAIN);
    }
    if (ok) {
        delivery.items[delivery.count++] = (struct delivery){peer, task, ready, finish, buffer, NULL};
        if (delivery.count > delivery.peak) delivery.peak = delivery.count;
    }
    pthread_mutex_unlock(&delivery_lock);
    return ok;
}

int desktop_wayland_defer(word peer, void *task, int (*ready)(void *), int (*finish)(void *)) {
    return defer_delivery(peer, task, ready, finish, 0);
}

int desktop_wayland_defer_replies(word peer, void *task, int (*ready)(void *), int (*finish)(void *)) {
    return defer_delivery(peer, task, ready, finish, 1);
}

static size_t hold_reply(struct delivery *item, int fd, const struct iovec *vec, size_t count) {
    struct held_reply *reply = item->reply;
    size_t size = 0, available = sizeof reply->bytes - (reply ? reply->length : 0);
    for (size_t i = 0; i < count; ++i) {
        if (vec[i].iov_len > available - size) return 0;
        size += vec[i].iov_len;
    }
    if (!size) return 0;
    if (!reply) {
        struct pollfd socket = {fd, POLLOUT, 0};
        if (poll(&socket, 1, 0) != 1 || socket.revents != POLLOUT) return 0;
        int capacity;
        socklen_t length = sizeof capacity;
        if (getsockopt(fd, SOL_SOCKET, SO_SNDBUF, &capacity, &length) ||
            length != sizeof capacity || capacity < (int)sizeof reply->bytes) return 0;
#ifdef SO_NWRITE
        int pending;
        length = sizeof pending;
        if (getsockopt(fd, SOL_SOCKET, SO_NWRITE, &pending, &length) || length != sizeof pending || pending)
            return 0;
#elif defined(TIOCOUTQ)
        int pending;
        if (ioctl(fd, TIOCOUTQ, &pending) || pending) return 0;
#endif
        int pin = fcntl(fd, F_DUPFD_CLOEXEC, 3);
        if (pin < 0) return 0;
        reply = malloc(sizeof *reply);
        if (!reply) {
            close(pin);
            return 0;
        }
        reply->fd = pin;
        reply->length = 0;
        item->reply = reply;
    }
    for (size_t i = 0; i < count; ++i) {
        if (!vec[i].iov_len) continue;
        memcpy(reply->bytes + reply->length, vec[i].iov_base, vec[i].iov_len);
        reply->length += vec[i].iov_len;
    }
    ++delivery.buffered;
    return size;
}

static long wayland_reply(word peer, int fd, const struct iovec *vec, size_t count) {
    pthread_mutex_lock(&delivery_lock);
    struct delivery *last = NULL, *batch = NULL;
    int eligible = 1;
    for (unsigned i = 0; i < delivery.count; ++i) {
        if (delivery.items[i].peer != peer) continue;
        last = &delivery.items[i];
        if (last->reply) batch = last;
        if (!last->buffer || !last->task) eligible = 0;
    }
    long held = 0;
    if (last && eligible && !last->ready(last->task)) {
        held = (long)hold_reply(batch ? batch : last, fd, vec, count);
        if (held && batch && batch != last) {
            last->reply = batch->reply;
            batch->reply = NULL;
        }
    }
    if (last && !held && !finish_deliveries(peer, DRAIN)) held = -5;
    pthread_mutex_unlock(&delivery_lock);
    return held;
}

int desktop_wayland_progress(void) {
    pthread_mutex_lock(&delivery_lock);
    int ok = finish_deliveries(0, SIGNALED);
    pthread_mutex_unlock(&delivery_lock);
    return ok;
}

int desktop_wayland_reap(void) {
    pthread_mutex_lock(&delivery_lock);
    int ok = finish_deliveries(0, PRESENT);
    pthread_mutex_unlock(&delivery_lock);
    return ok;
}

int desktop_wayland_complete(word peer) {
    pthread_mutex_lock(&delivery_lock);
    int ok = finish_deliveries(peer, DRAIN);
    pthread_mutex_unlock(&delivery_lock);
    return ok;
}

static void set_upload(int i, struct upload_map map) {
    pthread_mutex_lock(&ticket_lock);
    uploads[i] = map;
    pthread_mutex_unlock(&ticket_lock);
}
#endif

static void drop_ticket(int index) {
    struct ticket *t = &tickets[index];
    if (t->purpose == CLIENT_POOL) pending_bytes -= t->size;
    close(t->pin);
    *t = tickets[--ticket_count];
}

static void display_reset(void) {
#if defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
    if (pool_socket >= 0) close(pool_socket);
    pool_socket = -1;
#endif
#ifdef LINXNU_WINIT
    pthread_mutex_lock(&delivery_lock);
    finish_deliveries(0, DRAIN);
    if (delivery.peak)
        fprintf(stderr, "Wayland import queue %u peak pending, %u capacity drains, %u ready at present, %u pending at present\n",
                delivery.peak, delivery.pressure, delivery.retired, delivery.pending);
    if (delivery.peak)
        fprintf(stderr, "Wayland replies %u buffered, %u batches sent, %u imports retired by callback, %u closed peers\n",
                delivery.buffered, delivery.sent, delivery.callbacks, delivery.disconnected);
    memset(&delivery, 0, sizeof delivery);
    pthread_mutex_unlock(&delivery_lock);
    pthread_mutex_lock(&ticket_lock);
    memset(uploads, 0, sizeof uploads);
    pthread_mutex_unlock(&ticket_lock);
#endif
    for (int i = 0; i < MAX_MAPS; ++i) {
        if (maps[i].owner) munmap((void *)maps[i].base, maps[i].span);
        free(maps[i].pages);
    }
    memset(maps, 0, sizeof maps);
    backing_bytes = mapped_bytes = 0;
    if (keymap >= 0) close(keymap);
    keymap = -1;
    connected = 0;
    pthread_mutex_lock(&ticket_lock);
    while (ticket_count) drop_ticket(ticket_count - 1);
    memset(clients, 0, sizeof clients);
    pthread_mutex_unlock(&ticket_lock);
}

static int anonymous_file(int fd, struct stat *st) {
    return !fstat(fd, st) && S_ISREG(st->st_mode) && !st->st_nlink &&
           st->st_uid == geteuid() && st->st_size >= 0 && st->st_size <= MAX_BUFFER;
}

#ifdef LINXNU_WINIT
int desktop_wayland_frame(const void *pixels) {
    int found = 0;
    pthread_mutex_lock(&ticket_lock);
    for (unsigned i = 0; i < MAX_MAPS; ++i) {
        if ((word)pixels - uploads[i].start < uploads[i].length) {
            found = 1;
            break;
        }
    }
    pthread_mutex_unlock(&ticket_lock);
    return found;
}

int desktop_wayland_pixels(const void *pixels, size_t bytes, struct desktop_pixels *out) {
    if (!pixels || !bytes || !out) return 0;
    int ok = 0;
    pthread_mutex_lock(&ticket_lock);
    for (unsigned i = 0; i < MAX_MAPS; ++i) {
        struct upload_map *m = &uploads[i];
        if (m->start != (word)pixels || m->length != bytes) continue;
        struct stat st;
        if (!anonymous_file(m->fd, &st) || (word)st.st_size != m->span) break;
        void *alias = mmap(NULL, m->span, PROT_READ, MAP_SHARED, m->fd, 0);
        if (alias == MAP_FAILED) break;
        *out = (struct desktop_pixels){alias, m->span, m->peer, !m->used};
        m->used = 1;
        ok = 1;
        break;
    }
    pthread_mutex_unlock(&ticket_lock);
    return ok;
}
#endif

static int same_file(int first, int second) {
    struct stat a, b;
    return anonymous_file(first, &a) && anonymous_file(second, &b) &&
           a.st_dev == b.st_dev && a.st_ino == b.st_ino;
}

int desktop_wayland_import(int fd) {
    struct stat st;
    if (channel[0] < 0 || keymap >= 0 || !anonymous_file(fd, &st) || st.st_size > (1 << 20))
        return 0;
    keymap = fcntl(fd, F_DUPFD_CLOEXEC, 3);
    return keymap >= 0;
}

static int claim(int fd, enum purpose purpose, word client) {
    for (int i = 0; i < ticket_count; ++i) {
        struct ticket *t = &tickets[i];
        if (t->purpose != purpose || t->client != client || !same_file(fd, t->pin)) continue;
        struct stat st;
        int valid = anonymous_file(fd, &st) && (word)st.st_size == t->size;
        int source = t->source;
        drop_ticket(i);
        return valid ? source : 0;
    }
    return 0;
}

int desktop_wayland_allowed(void *context, int fd) {
    (void)context;
    pthread_mutex_lock(&ticket_lock);
    int ok = claim(fd, DISPLAY_BUFFER, 0);
    pthread_mutex_unlock(&ticket_lock);
    return ok;
}

static struct client *peer_for(int socket) {
    for (int i = 0; i < MAX_TICKETS; ++i)
        if (clients[i].id && clients[i].socket == socket) return &clients[i];
    return NULL;
}

static void retire(struct client *c, int all) {
    for (int i = ticket_count - 1; i >= 0; --i)
        if (tickets[i].client == c->id && (all || tickets[i].purpose == CLIENT_POOL))
            drop_ticket(i);
    c->open = 0;
    if (all) *c = (struct client){0};
}

static void peer_closed(word id) {
#ifdef LINXNU_WINIT
    desktop_wayland_complete(id);
#endif
    pthread_mutex_lock(&ticket_lock);
    for (int i = 0; i < MAX_TICKETS; ++i)
        if (clients[i].id == id) retire(&clients[i], 0);
    pthread_mutex_unlock(&ticket_lock);
}

static word new_peer(int socket) {
    pthread_mutex_lock(&ticket_lock);
    struct client *c = peer_for(socket);
    if (c) retire(c, 1);
    word id = 0;
    for (int i = 0; i < MAX_TICKETS; ++i) {
        if (clients[i].id) continue;
        id = ++client_serial;
        clients[i] = (struct client){id, socket, 1};
        break;
    }
    pthread_mutex_unlock(&ticket_lock);
    return id;
}

static int forget_peer(int socket) {
    pthread_mutex_lock(&ticket_lock);
    struct client *c = peer_for(socket);
    if (c) retire(c, 1);
    pthread_mutex_unlock(&ticket_lock);
    return c != NULL;
}

void desktop_wayland_disconnect(int socket) {
    if (forget_peer(socket)) close(socket);
}

int desktop_wayland_keymap(int socket, int fd) {
    pthread_mutex_lock(&ticket_lock);
    struct client *c = peer_for(socket);
    int ok = c && claim(fd, CLIENT_KEYMAP, c->id) && !fcntl(fd, F_SETFD, FD_CLOEXEC);
    pthread_mutex_unlock(&ticket_lock);
    return ok;
}

#ifdef LINXNU_QT
int desktop_wayland_attach(int display, int allocator) {
    if (channel[0] < 0 || connected || display == allocator ||
        !lx_unnamed_socket(display, SOCK_STREAM) || !lx_unnamed_socket(allocator, SOCK_STREAM)) return -1;
    int duplicate = fcntl(display, F_DUPFD_CLOEXEC, 3);
    if (duplicate < 0) return -1;
    int control = fcntl(allocator, F_DUPFD_CLOEXEC, 3);
    int flags = fcntl(duplicate, F_GETFL);
    int mode = control >= 0 ? fcntl(control, F_GETFL) : -1;
    int ok = mode >= 0 && flags >= 0 && !fcntl(control, F_SETFL, mode & ~O_NONBLOCK) &&
             !fcntl(duplicate, F_SETFL, flags | O_NONBLOCK);
#ifdef SO_NOSIGPIPE
    int on = 1;
    ok = ok && !setsockopt(duplicate, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on) &&
         !setsockopt(control, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
#endif
    int fd = ok ? create(DISPLAY, 0, duplicate) : -1;
    if (fd < 0) {
        close(duplicate);
        if (control >= 0) close(control);
    } else {
        pool_socket = control;
        connected = 1;
    }
    return fd;
}
#endif

int desktop_wayland_pair(int *server) {
    if (!server || channel[0] < 0 || connected) return -22;
    int pair[2], rc = pair_create(pair);
    if (rc) return rc;
    int flags = fcntl(pair[1], F_GETFL);
    if (flags < 0 || fcntl(pair[1], F_SETFL, flags & ~O_NONBLOCK)) {
        close_pair(pair);
        return -5;
    }
    int fd = create(DISPLAY, 0, pair[0]);
    if (fd < 0) close_pair(pair);
    else {
        connected = 1;
        *server = pair[1];
    }
    return fd;
}

void desktop_wayland_stop(void) {
    listeners_stop();
    for (int i = 0; i < COUNT; ++i) {
        if (objects[i].kind == DISPLAY) shutdown(objects[i].handle, SHUT_WR);
        if (objects[i].kind == PEER) shutdown(objects[i].handle, SHUT_RDWR);
    }
}

static int private_file(void) {
#ifdef __linux__
    int fd = memfd_create("linxnu-display", MFD_CLOEXEC | MFD_ALLOW_SEALING);
#else
    char name[] = "/tmp/.linxnu-display.XXXXXX";
    int fd = mkstemp(name);
    if (fd >= 0 && (unlink(name) || fcntl(fd, F_SETFD, FD_CLOEXEC))) {
        close(fd);
        return -1;
    }
#endif
    struct stat st;
    if (fd >= 0 && !anonymous_file(fd, &st)) {
        close(fd);
        return -1;
    }
    return fd;
}

static int allocate_pool(int socket, size_t bytes, int source) {
    if (!bytes || bytes > MAX_BUFFER) return -22;
    pthread_mutex_lock(&ticket_lock);
    struct client *c = peer_for(socket);
    int result = -9;
    if (!c || !c->open) goto finished;
    result = -24;
    if (ticket_count == MAX_TICKETS || bytes > BACKING_LIMIT - pending_bytes) goto finished;
    int fd = private_file();
    if (fd < 0) {
        result = (int)failure(errno);
        goto finished;
    }
    if (ftruncate(fd, (off_t)bytes)) goto failed;
#ifdef __linux__
    if (fcntl(fd, F_ADD_SEALS, F_SEAL_SEAL | F_SEAL_SHRINK | F_SEAL_GROW)) goto failed;
#endif
    int pin = fcntl(fd, F_DUPFD_CLOEXEC, 3);
    if (pin < 0) goto failed;
    tickets[ticket_count++] = (struct ticket){pin, CLIENT_POOL, c->id, bytes, source};
    pending_bytes += bytes;
    result = fd;
    goto finished;
failed:
    result = (int)failure(errno);
    close(fd);
finished:
    pthread_mutex_unlock(&ticket_lock);
    return result;
}

int desktop_wayland_pool(int socket, size_t bytes) {
    return allocate_pool(socket, bytes, FILE_IMPORT);
}

int desktop_wayland_frame_pool(int socket, size_t bytes) {
    return allocate_pool(socket, bytes, FRAME_IMPORT);
}

static int backing_install(int host, int flags, int readonly, int seals) {
    struct stat st;
    if (!anonymous_file(host, &st) || (word)st.st_size > BACKING_LIMIT - backing_bytes) return -12;
    int fd = create(SHARED, flags, host);
    if (fd < 0) return fd;
    struct object *o = lookup(fd);
    o->size = (word)st.st_size;
    o->identity = generation;
    o->readonly = readonly;
    o->seals = seals;
    backing_bytes += o->size;
    return fd;
}

static long private_backing(int flags, int seals, int temporary) {
    int host = private_file();
    if (host < 0) return failure(errno);
    int fd = backing_install(host, flags, 0, seals);
    if (fd < 0) close(host);
    else lookup(fd)->temporary = temporary;
    return fd;
}

enum { A64_MFD_NOEXEC_SEAL = 8, A64_F_SEAL_EXEC = 32 };

static long backing_create(const word *r, thread_range valid) {
    int seals = r[1] & 2 ? 0 : 1;
    if (r[1] & ~3ul) {
#ifdef LINXNU_DESKTOP_COMMANDS
        if (r[1] != (A64_MFD_NOEXEC_SEAL | 3) || !wayland_pipe_client()) return -22;
        seals = A64_F_SEAL_EXEC;
#else
        return -22;
#endif
    }
    for (word i = 0;; ++i) {
        if (i > 249) return -22;
        if (r[0] > ULONG_MAX - i || !valid(r[0] + i, 1, 0)) return -14;
        if (!*(const unsigned char *)(r[0] + i)) break;
    }
    long fd = private_backing((r[1] & 1) ? CE : 0, seals, 0);
#ifdef LINXNU_DESKTOP_COMMANDS
    if (fd >= 0 && r[1] == 1 && wayland_pipe_client() && !strcmp((const char *)r[0], "gdk-wayland"))
        lookup((int)fd)->gdk_pool = 1;
#endif
    return fd;
}

static void backing_closed(struct object *o) {
    if (o->maps || o->refs) return;
    backing_bytes -= o->size;
    close(o->handle);
    *o = (struct object){0};
}

static long backing_control(struct object *o, const word *r) {
    if (o->kind != SHARED) return -22;
    if (r[1] == 1034) return o->seals;
    if (r[2] & ~15ul) return -22;
    if (o->readonly || (o->seals & 1)) return -1;
    if (r[2] & 8) {
        for (int i = 0; i < MAX_MAPS; ++i)
            if (maps[i].owner == o && maps[i].shared && (maps[i].access & 2)) return -16;
    }
    o->seals |= (int)r[2];
    return 0;
}

#if defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
static long acquire_pool(struct object *o, word size, int *alias) {
    struct stat st;
    int fd = lx_pool_request(pool_socket, (uint32_t)size | (alias ? LX_FRAME_REQUEST : 0), &st);
    if (fd < 0) return -5;
    if (alias) {
        for (unsigned i = 0; i < COUNT; ++i) {
            if (objects[i].kind == SHARED && same_file(objects[i].handle, fd)) {
                close(fd);
                return -5;
            }
        }
        *alias = fcntl(fd, F_DUPFD_CLOEXEC, 3);
        if (*alias < 0) {
            close(fd);
            return -24;
        }
    }
    if (o->handle >= 0) close(o->handle);
    o->handle = fd;
    o->seals |= 6;
    backing_bytes += size;
    o->size = size;
    return 0;
}
#endif

#ifdef LINXNU_CLIENT_EGL
static _Thread_local struct client_frame_request {
    int guest, alias;
    word capacity;
} *frame_request;

int desktop_client_frame(int guest, size_t bytes, int (*resize)(int, long), size_t *span) {
    if (frame_request || !in_range(guest) || !bytes || bytes > MAX_BUFFER || !resize || !span) return -1;
    word capacity = (bytes + PAGE_SIZE_GUEST - 1) & ~(word)(PAGE_SIZE_GUEST - 1);
    struct client_frame_request request = {guest, -1, capacity};
    frame_request = &request;
    int status = resize(guest, (long)capacity);
    frame_request = NULL;
    if (status || request.alias < 0) {
        if (request.alias >= 0) close(request.alias);
        return -1;
    }
    *span = capacity;
    return request.alias;
}

static long frame_resize(struct object *o, const word *r) {
    struct client_frame_request *request = frame_request;
    frame_request = NULL;
    if (pool_socket < 0 || r[0] != (word)request->guest || r[1] != request->capacity ||
        lookup(request->guest) != o || !slots[request->guest - FIRST].cloexec ||
        o->readonly || o->maps || o->size || o->imported || o->temporary || o->refs != 1 ||
        o->seals != 3 || request->capacity > BACKING_LIMIT - backing_bytes) return -22;
    return acquire_pool(o, request->capacity, &request->alias);
}
#endif

static long backing_resize(struct object *o, word size) {
    if (o->readonly) return -9;
    if (size > MAX_BUFFER) return -27;
    if (size == o->size) return 0;
    if ((o->seals & (size < o->size ? 2 : 4))) return -1;
    if (size < o->size && o->maps) return -16;
    if (size > BACKING_LIMIT - backing_bytes + o->size) return -12;
#if defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
    int seals = o->seals & ~A64_F_SEAL_EXEC;
    int client_pool = seals == 2 || seals == 3 || o->seals == A64_F_SEAL_EXEC;
#ifdef LINXNU_DESKTOP_COMMANDS
    client_pool |= o->gdk_pool;
#endif
    if (pool_socket >= 0 && !o->size && !o->maps && client_pool)
        return acquire_pool(o, size, NULL);
#endif
    pthread_mutex_lock(&ticket_lock);
    if (ftruncate(o->handle, (off_t)size)) {
        long rc = failure(errno);
        pthread_mutex_unlock(&ticket_lock);
        return rc;
    }
    if (size > o->size) {
        for (int i = 0; i < ticket_count; ++i) {
            struct ticket *t = &tickets[i];
            if (t->purpose == DISPLAY_BUFFER && t->size == o->size && same_file(o->handle, t->pin))
                t->size = size;
        }
    }
    backing_bytes = backing_bytes - o->size + size;
    o->size = size;
    pthread_mutex_unlock(&ticket_lock);
    return 0;
}

static long backing_at(struct object *o, struct request *req, int receive, word start) {
    if (start > MAX_BUFFER) return -22;
    if (!receive) {
        if (o->readonly) return -9;
        if (o->seals & 8) return -1;
        if (req->total > MAX_BUFFER - start) return -27;
        if (req->total && start + req->total > o->size) {
            long rc = backing_resize(o, start + req->total);
            if (rc) return rc;
        }
    }
    word done = 0;
    for (int i = 0; i < req->count; ++i) {
        struct iovec v = req->vec[i];
        if (!v.iov_len) continue;
        if (start + done >= o->size) break;
        if (v.iov_len > o->size - start - done) v.iov_len = o->size - start - done;
        off_t offset = (off_t)(start + done);
        ssize_t n = receive ? pread(o->handle, v.iov_base, v.iov_len, offset) :
                              pwrite(o->handle, v.iov_base, v.iov_len, offset);
        if (n < 0) return done ? (long)done : failure(errno);
        done += (word)n;
        if ((word)n != v.iov_len) break;
    }
    return (long)done;
}

static long backing_io(struct object *o, struct request *req, int receive) {
    long rc = backing_at(o, req, receive, o->value);
    if (rc > 0) o->value += (word)rc;
    return rc;
}

#ifdef LINXNU_QT
long desktop_sendfile(const word *r, syscall_fn call, service_fn dispatch, thread_range valid) {
    if (r[0] < 3 || r[0] >= FIRST || r[1] < FIRST || r[1] >= LIMIT) return -9;
    struct object *source = lookup((int)r[1]);
    if (!source || source->kind != SHARED || source->imported) return -9;
    word request[9] = {r[0], [8] = STREAM_FD};
    long dest = dispatch(request, NULL, NULL, NULL);
    if (dest < 0) return dest;
    word offset = source->value;
    if (r[2]) {
        if (!valid(r[2], sizeof offset, 0) || !valid(r[2], sizeof offset, 1)) return -14;
        memcpy(&offset, (const void *)r[2], sizeof offset);
    }
    if (offset > LONG_MAX) return -22;
    if (offset >= source->size || !r[3]) return 0;
    word limit = source->size - offset;
    if (r[3] < limit) limit = r[3];
    unsigned char data[4096];
    word done = 0;
    while (done < limit) {
        word chunk = limit - done;
        if (chunk > sizeof data) chunk = sizeof data;
        struct request req = {.vec = {{data, chunk}}, .count = 1, .total = chunk};
        long n = backing_at(source, &req, 1, offset + done);
        if (n <= 0) {
            if (!done) return n;
            break;
        }
        long args[6] = {dest, (long)data, n};
        long wrote = call(64, args);
        if (wrote <= 0) {
            if (!done) return wrote;
            break;
        }
        done += (word)wrote;
        if (wrote != n) break;
    }
    offset += done;
    if (r[2]) memcpy((void *)r[2], &offset, sizeof offset);
    else source->value = offset;
    return (long)done;
}
#endif

static long file_stat(thread_range valid, int extended, word address, uint32_t mode,
                      uint32_t links, word inode, word length) {
    word size = extended ? 256 : 128;
    if (!valid(address, size, 1)) return -14;
    unsigned char data[256] = {0};
    uint64_t blocks = (length + 511) / 512;
    uint32_t block = PAGE_SIZE_GUEST;
    if (extended) {
        uint32_t mask = 0x71f;
        memcpy(data, &mask, 4);
        memcpy(data + 4, &block, 4);
        memcpy(data + 16, &links, 4);
        memcpy(data + 20, &peer_uid, 4);
        memcpy(data + 24, &peer_gid, 4);
        memcpy(data + 28, &mode, 2);
        memcpy(data + 32, &inode, 8);
        memcpy(data + 40, &length, 8);
        memcpy(data + 48, &blocks, 8);
    } else {
        memcpy(data + 8, &inode, 8);
        memcpy(data + 16, &mode, 4);
        memcpy(data + 20, &links, 4);
        memcpy(data + 24, &peer_uid, 4);
        memcpy(data + 28, &peer_gid, 4);
        memcpy(data + 48, &length, 8);
        memcpy(data + 56, &block, 4);
        memcpy(data + 64, &blocks, 8);
    }
    memcpy((void *)address, data, size);
    return 0;
}

static long backing_stat(const word *r, thread_range valid, struct object *o) {
    int extended = r[8] == 291;
    word address = r[1];
    if (r[8] != 80) {
        if (!valid(r[1], 1, 0)) return -14;
        if (*(const unsigned char *)r[1]) return -20;
        if (!(r[extended ? 2 : 3] & 0x1000)) return -2;
        address = r[extended ? 4 : 2];
    }
    return file_stat(valid, extended, address, 0100000 | (o->readonly ? 0400 : 0600),
                     0, o->identity, o->size);
}

static long punch_error(int error) {
    if (error == EOPNOTSUPP || error == ENOTSUP || error == ENOSYS || error == ENOTTY) return -95;
    switch (error) {
    case EPERM: return -1;
    case EACCES: return -13;
    case EBUSY: return -16;
    case EFBIG: return -27;
    case ENOSPC: return -28;
    default: return failure(error);
    }
}

#ifdef __APPLE__
static long zero_fragment(int fd, word start, word end) {
    static const unsigned char zeros[4096];
    while (start < end) {
        word count = end - start;
        if (count > sizeof zeros) count = sizeof zeros;
        ssize_t n = pwrite(fd, zeros, count, (off_t)start);
        if (n < 0) return punch_error(errno);
        if (!n) return -5;
        start += (word)n;
    }
    return 0;
}

static long discard_pages(int fd, word first, word last) {
    if (last <= first) return 0;
    fpunchhole_t hole = {.fp_offset = (off_t)first, .fp_length = (off_t)(last - first)};
    if (fcntl(fd, F_PUNCHHOLE, &hole) >= 0) return 0;
    int error = errno;
    if (error == EINVAL || error == EBUSY || punch_error(error) == -95)
        return zero_fragment(fd, first, last);
    return punch_error(error);
}
#endif

static long backing_punch(struct object *o, word start, word length) {
    if (length > LONG_MAX - start) return -27;
    if (o->imported || (o->seals & 8)) return -1;
    struct stat st;
    if (!anonymous_file(o->handle, &st) || (word)st.st_size != o->size) return -5;
#ifdef __APPLE__
    if (start >= o->size) return 0;
    word end = start + length;
    if (end > o->size) end = o->size;
    if (end - start < PAGE_SIZE_GUEST) return zero_fragment(o->handle, start, end);
    struct statfs volume;
    if (fstatfs(o->handle, &volume)) return punch_error(errno);
    word block = volume.f_bsize;
    if (!block || block > MAX_BUFFER || (block & (block - 1))) return -95;
    if (block < PAGE_SIZE_GUEST) block = PAGE_SIZE_GUEST;
    word first = (start + block - 1) / block * block;
    word last = end - end % block;
    if (first >= last) return zero_fragment(o->handle, start, end);
    long rc = zero_fragment(o->handle, start, first);
    while (!rc && first < last) {
        word limit = last, covered = first;
        for (int i = 0; i < MAX_MAPS; ++i) {
            const struct mapped_file *m = &maps[i];
            if (m->owner != o || m->shared) continue;
            word a = m->offset / block * block;
            word b = (m->offset + m->length + block - 1) / block * block;
            if (a > first && a < limit) limit = a;
            if (a <= first && b > covered) covered = b < last ? b : last;
        }
        if (covered > first) {
            rc = zero_fragment(o->handle, first, covered);
            first = covered;
        } else {
            rc = discard_pages(o->handle, first, limit);
            first = limit;
        }
    }
    return rc ? rc : zero_fragment(o->handle, last, end);
#else
    if (start >= o->size) return 0;
    if (length > MAX_BUFFER - start) length = MAX_BUFFER - start;
    if (fallocate(o->handle, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, (off_t)start, (off_t)length))
        return punch_error(errno);
    return 0;
#endif
}

static long backing_call(const word *r, thread_range valid, struct object *o) {
    enum { A64_PUNCH_KEEP_SIZE = 3 };
    if (o->kind != SHARED) return r[8] == 62 ? -29 : -95;
    switch (r[8]) {
    case 46:
#ifdef LINXNU_CLIENT_EGL
        if (frame_request) return frame_resize(o, r);
#endif
        return backing_resize(o, r[1]);
    case 47:
        if ((long)r[2] < 0 || (long)r[3] <= 0) return -22;
        if (r[1] && r[1] != A64_PUNCH_KEEP_SIZE) return -95;
        if (o->readonly) return -9;
        if (r[1] == A64_PUNCH_KEEP_SIZE) return backing_punch(o, r[2], r[3]);
        if (r[2] > MAX_BUFFER || r[3] > MAX_BUFFER - r[2]) return -27;
        return r[2] + r[3] > o->size ? backing_resize(o, r[2] + r[3]) : 0;
    case 62: {
        if (r[2] > 2) return -22;
        long base = r[2] == 2 ? (long)o->size : r[2] ? (long)o->value : 0;
        long offset = (long)r[1];
        if (offset < -base || offset > MAX_BUFFER - base) return -22;
        o->value = (word)(base + offset);
        return (long)o->value;
    }
    case 67: case 68: {
        if (r[2] > INT_MAX) return -22;
        struct request req = {.vec = {{(void *)r[1], r[2]}}, .count = 1, .total = r[2]};
        if (!accessible(&req, valid, r[8] == 67)) return -14;
        return backing_at(o, &req, r[8] == 67, r[3]);
    }
    default: return backing_stat(r, valid, o);
    }
}

static word page_size(word n) {
    return (n + PAGE_SIZE_GUEST - 1) & ~(word)(PAGE_SIZE_GUEST - 1);
}

static int permission(word mode) {
    return ((mode & 1) ? PROT_READ : 0) | ((mode & 2) ? PROT_WRITE : 0);
}

static long backing_map(const word *r, struct object *o) {
    if (!o || o->kind != SHARED) return -9;
    word length = r[1], offset = r[5], access = r[2];
    int shared = r[3] == 1;
    if (!length || (!shared && r[3] != 2 && r[3] != 0x4002) || offset % PAGE_SIZE_GUEST ||
        offset > o->size || length > o->size - offset) return -22;
    if ((access & ~3ul) || (shared && (access & 2) && (o->readonly || (o->seals & 8)))) return -13;
    int i = 0;
    while (i < MAX_MAPS && maps[i].owner) ++i;
    if (i == MAX_MAPS || page_size(length) > MAP_LIMIT - mapped_bytes) return -12;
    long host_page = sysconf(_SC_PAGESIZE);
    if (host_page < 1 || PAGE_SIZE_GUEST % host_page) return -22;
    word span = page_size(length) + 3 * PAGE_SIZE_GUEST;
    void *reserved = mmap(NULL, span, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (reserved == MAP_FAILED) return -12;
    word base = (word)reserved, start = page_size(base) + PAGE_SIZE_GUEST;
    if (!base || base > LONG_MAX - span || start < base || start - base > span - page_size(length)) {
        munmap(reserved, span);
        return -12;
    }
    int flags = shared ? MAP_SHARED : MAP_PRIVATE;
    void *data = mmap((void *)start, length, permission(access), flags | MAP_FIXED,
                      o->handle, (off_t)offset);
    if (data == MAP_FAILED) {
        munmap(reserved, span);
        return -12;
    }
    unsigned char *pages = NULL;
    if (!shared && !o->imported) {
        size_t count = page_size(length) / PAGE_SIZE_GUEST;
        pages = malloc(count);
        if (!pages) {
            munmap(reserved, span);
            return -12;
        }
        memset(pages, (int)access, count);
    }
    maps[i] = (struct mapped_file){o, base, span, start, length, offset, (int)access, shared, pages};
#ifdef LINXNU_WINIT
    word capacity = page_size(length);
#ifndef __APPLE__
    if (o->size == length) capacity = length;
#endif
    if (shared && !offset && (access & 1) && o->imported == FRAME_IMPORT && !o->readonly &&
        o->seals == 7 && o->frame_peer && o->size == capacity)
        set_upload(i, (struct upload_map){start, length, o->size, o->frame_peer, o->handle, 0});
#endif
    mapped_bytes += page_size(length);
    ++o->maps;
    return (long)start;
}

#ifdef LINXNU_DESKTOP_COMMANDS
long desktop_wal_map(int host, word access) {
    int fd = backing_install(host, CE, access == 1, 7);
    if (fd < 0) {
        close(host);
        return fd;
    }
    word request[6] = {0, SESSION_WAL_BYTES, access, 1, (word)fd, 0};
    long result = backing_map(request, lookup(fd));
    release(fd);
    return result;
}
#endif

int desktop_events_valid(word pointer, word length, int writing) {
    if (!length || !mapped_bytes) return 0;
    for (int i = 0; i < MAX_MAPS; ++i) {
        const struct mapped_file *m = &maps[i];
        if (!m->owner || pointer < m->start || length > m->length ||
            pointer - m->start > m->length - length) continue;
        int need = writing ? 2 : 1;
        if (!m->pages) return !!(m->access & need);
        word offset = pointer - m->start;
        for (word j = offset / PAGE_SIZE_GUEST; j <= (offset + length - 1) / PAGE_SIZE_GUEST; ++j)
            if (!(m->pages[j] & need)) return 0;
        return 1;
    }
    return 0;
}

static int backing_change(const word *r, long *result) {
    if (!mapped_bytes) return 0;
    for (int i = 0; i < MAX_MAPS; ++i) {
        struct mapped_file *m = &maps[i];
        if (!m->owner || r[0] < m->base || r[0] - m->base >= m->span) continue;
        *result = -22;
        if (m->pages && (r[8] == 226 || r[8] == 222)) {
            if (!r[1] || r[1] > MAX_BUFFER || r[0] < m->start || r[0] % PAGE_SIZE_GUEST ||
                r[0] - m->start + page_size(r[1]) > page_size(m->length)) return 1;
            if (r[2] & ~3ul) {
                *result = -13;
                return 1;
            }
            word n = page_size(r[1]);
            if (r[8] == 222) {
                if (r[2] || r[3] != 0x32 || r[5]) return 1;
                if (mmap((void *)r[0], n, PROT_NONE, MAP_ANON | MAP_PRIVATE | MAP_FIXED, -1, 0)
                    == MAP_FAILED) return 1;
                *result = (long)r[0];
            } else {
                if (mprotect((void *)r[0], n, permission(r[2]))) return 1;
                *result = 0;
            }
            memset(m->pages + (r[0] - m->start) / PAGE_SIZE_GUEST, (int)r[2], n / PAGE_SIZE_GUEST);
            return 1;
        }
        if (r[0] != m->start || !r[1] || r[1] > MAX_BUFFER ||
            page_size(r[1]) != page_size(m->length)) return 1;
#ifdef LINXNU_WINIT
        if (r[8] == 215 || (r[8] == 226 && !(r[2] & 1))) set_upload(i, (struct upload_map){0});
#endif
        if (r[8] == 215) {
            struct object *o = m->owner;
            if (munmap((void *)m->base, m->span)) return 1;
            mapped_bytes -= page_size(m->length);
            free(m->pages);
            *m = (struct mapped_file){0};
            --o->maps;
            backing_closed(o);
            *result = 0;
        } else if (r[8] == 226) {
            if (r[2] & ~(word)m->access) *result = -13;
            else if (!mprotect((void *)m->start, m->length, permission(r[2]))) {
                m->access = (int)r[2];
                *result = 0;
            }
        }
        return 1;
    }
    return 0;
}

static int wayland_pipe_client(void) {
#if defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
    return connected && pool_socket >= 0;
#else
    return 0;
#endif
}

static int wayland_writer(const struct object *socket, int host) {
    if (!socket->client && !(socket->kind == DISPLAY && wayland_pipe_client())) return 0;
    int flags = fcntl(host, F_GETFL);
    struct stat info, local;
    return flags >= 0 && (flags & (O_ACCMODE | O_NONBLOCK)) == (O_WRONLY | O_NONBLOCK) &&
           !fstat(host, &info) && S_ISFIFO(info.st_mode) && !fstat(channel[1], &local) &&
           info.st_dev == local.st_dev && info.st_rdev == local.st_rdev &&
           info.st_nlink == local.st_nlink && info.st_uid == local.st_uid;
}

static long outgoing(const struct linux_message *header, struct rights *rights, const struct object *socket) {
    if (!header->bytes) return 0;
    struct linux_ancillary c;
    if (header->bytes < sizeof c + 4 || header->bytes > sizeof c + MAX_RIGHTS * 4) return -22;
    memcpy(&c, (void *)header->control, sizeof c);
    if (socket->peer_pid && c.level == 1 && c.type == 2) {
        if (c.length != sizeof c + 12 || (header->bytes != c.length && header->bytes != 32)) return -22;
        int id[3];
        memcpy(id, (void *)(header->control + sizeof c), sizeof id);
        return id[0] == getpid() && id[1] == peer_uid && id[2] == peer_gid ? 0 : -1;
    }
    if (c.level != 1 || c.type != 1 || c.length < sizeof c + 4 || c.length > header->bytes ||
        c.length % 4 || (header->bytes != c.length &&
                         header->bytes != ((c.length + 7) & ~7ul))) return -22;
    rights->count = (int)((c.length - sizeof c) / 4);
    memcpy(rights->fd, (void *)(header->control + sizeof c), rights->count * 4);
    for (int i = 0; i < rights->count; ++i) {
        int fd = rights->fd[i];
        struct object *o = lookup(fd);
        if (!o) return -9;
        if (o->kind == WRITER && o->native_pipe) {
            if (!!socket->client != !!o->imported || !wayland_writer(socket, o->handle)) return -1;
        } else if (o->kind != SHARED || o->imported) return -1;
        rights->token[i] = slots[fd - FIRST].generation;
    }
    return 0;
}

static int prepare_keymap(struct object *target) {
    if (!target->size || target->size > 1u << 20) return 0;
    if (target->temporary && (target->refs != 1 || target->maps)) return 0;
    if (target->temporary && target->seals != 15) {
#ifdef __linux__
        if (fcntl(target->handle, F_ADD_SEALS,
                  F_SEAL_SEAL | F_SEAL_WRITE | F_SEAL_SHRINK | F_SEAL_GROW)) return 0;
#endif
        target->seals = 15;
    }
    return target->seals == 15;
}

static long transmit(struct object *o, struct msghdr *msg, const struct rights *rights) {
#ifdef LINXNU_WINIT
    if (o->client && !rights->count) {
        long held = wayland_reply(o->client, o->handle, msg->msg_iov, msg->msg_iovlen);
        if (held) return held;
    } else if (o->client && !desktop_wayland_complete(o->client)) return -5;
#endif
    union control_buffer control = {0};
    int count = rights->count;
    if (count && o->kind == PEER && !o->client) return -1;
    if (count) {
        size_t bytes = count * sizeof(int);
        msg->msg_control = control.data;
        msg->msg_controllen = CMSG_SPACE(bytes);
        struct cmsghdr *c = CMSG_FIRSTHDR(msg);
        if (!c) return -22;
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(bytes);
        for (int i = 0; i < count; ++i) {
            int fd = rights->fd[i];
            struct object *target = lookup(fd);
            if (!target || slots[fd - FIRST].generation != rights->token[i]) return -9;
            if (target->temporary && (!o->client || count != 1)) return -1;
            memcpy((unsigned char *)CMSG_DATA(c) + i * sizeof(int), &target->handle, sizeof(int));
        }
    }
    pthread_mutex_lock(&ticket_lock);
    int previous = ticket_count;
    long result = -24;
    if (ticket_count + count > MAX_TICKETS) goto finished;
    if (count && o->client) {
        int i = 0;
        while (i < MAX_TICKETS && clients[i].id != o->client) ++i;
        if (i == MAX_TICKETS || !clients[i].open) {
            result = -32;
            goto finished;
        }
    }
#if defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
    if (o->kind == DISPLAY && pool_socket >= 0) {
        result = sendmsg(o->handle, msg, MSG_DONTWAIT | send_flags());
        if (result < 0) result = failure(errno);
        goto finished;
    }
#endif
    for (int i = 0; i < count; ++i) {
        struct object *target = lookup(rights->fd[i]);
        if (target->native_pipe) continue;
        if (o->client && !prepare_keymap(target)) {
            result = -1;
            goto finished;
        }
        int pin = fcntl(target->handle, F_DUPFD_CLOEXEC, 3);
        if (pin < 0) goto finished;
        enum purpose kind = o->client ? CLIENT_KEYMAP : DISPLAY_BUFFER;
        tickets[ticket_count++] = (struct ticket){pin, kind, o->client, target->size, FILE_IMPORT};
    }
    result = sendmsg(o->handle, msg, MSG_DONTWAIT | send_flags());
    if (result < 0) result = failure(errno);
finished:
    if (result <= 0) while (ticket_count > previous) drop_ticket(ticket_count - 1);
    pthread_mutex_unlock(&ticket_lock);
    return result;
}

static long incoming(struct object *o, struct msghdr *msg, struct linux_message *header, int flags) {
    union control_buffer control = {0};
    msg->msg_control = control.data;
    msg->msg_controllen = sizeof control.data;
    int options = MSG_DONTWAIT;
#ifdef MSG_CMSG_CLOEXEC
    options |= MSG_CMSG_CLOEXEC;
#endif
    ssize_t bytes = recvmsg(o->handle, msg, options);
    if (bytes < 0) return failure(errno);
    header->flags = (msg->msg_flags & MSG_CTRUNC) ? 8 : 0;
#if defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
    if (o->kind == DISPLAY && header->flags)
        fputs("Wayland keymap control data truncated\n", stderr);
#endif
    int descriptors[MAX_RIGHTS], count = 0;
    for (struct cmsghdr *c = CMSG_FIRSTHDR(msg); c; c = CMSG_NXTHDR(msg, c)) {
        if (c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS ||
            c->cmsg_len < CMSG_LEN(0)) {
            header->flags |= 8;
            continue;
        }
        size_t length = c->cmsg_len - CMSG_LEN(0);
        if (length % sizeof(int)) header->flags |= 8;
        for (size_t pos = 0; pos + sizeof(int) <= length; pos += sizeof(int)) {
            int host, guest = -1;
            memcpy(&host, (unsigned char *)CMSG_DATA(c) + pos, sizeof host);
            if (wayland_writer(o, host)) {
                if (count < MAX_RIGHTS && header->bytes >= 16 + (word)(count + 1) * 4 &&
                    !fcntl(host, F_SETFD, FD_CLOEXEC) && pipe_writer(host))
                    guest = create(WRITER, (flags & 0x40000000) ? CE : 0, host);
                if (guest < 0) {
                    close(host);
                    header->flags |= 8;
                } else {
                    lookup(guest)->native_pipe = 1;
                    lookup(guest)->imported = 1;
                    descriptors[count++] = guest;
                }
                continue;
            }
            int allowed = o->kind == DISPLAY && keymap >= 0 && same_file(host, keymap);
#if defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
            if (!allowed && o->kind == DISPLAY) {
                allowed = lx_confirm_keymap(pool_socket, host);
                if (!allowed) fprintf(stderr, "Wayland keymap confirmation failed (errno %d)\n", errno);
            }
#endif
            if (o->client) {
                pthread_mutex_lock(&ticket_lock);
                allowed = claim(host, CLIENT_POOL, o->client);
                pthread_mutex_unlock(&ticket_lock);
            }
            if (allowed && count < MAX_RIGHTS && header->bytes >= 16 + (word)(count + 1) * 4 &&
                !fcntl(host, F_SETFD, FD_CLOEXEC))
                guest = backing_install(host, (flags & 0x40000000) ? CE : 0, !o->client,
                                        o->client ? 7 : 15);
#if defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
            if (o->kind == DISPLAY)
                fputs(!allowed ? "Wayland keymap identity rejected\n" :
                      guest < 0 ? "Wayland keymap import failed\n" : "Wayland keymap accepted\n", stderr);
#endif
            if (guest < 0) {
                close(host);
                header->flags |= 8;
            } else {
                lookup(guest)->imported = allowed;
#ifdef LINXNU_WINIT
                if (allowed == FRAME_IMPORT) lookup(guest)->frame_peer = o->client;
#endif
                descriptors[count++] = guest;
            }
        }
    }
    if (count) {
        struct linux_ancillary answer = {16 + (word)count * 4, 1, 1};
        word space = (answer.length + 7) & ~7ul;
        if (header->bytes > space) header->bytes = space;
        memset((void *)header->control, 0, header->bytes);
        memcpy((void *)header->control, &answer, sizeof answer);
        memcpy((void *)(header->control + 16), descriptors, count * 4);
    } else if (bytes && o->peer_pid && o->passcred) {
        struct linux_ancillary answer = {28, 1, 2};
        int id[3] = {o->peer_pid, peer_uid, peer_gid};
        if (header->bytes >= 28) {
            if (header->bytes > 32) header->bytes = 32;
            memset((void *)header->control, 0, header->bytes);
            memcpy((void *)header->control, &answer, sizeof answer);
            memcpy((void *)(header->control + sizeof answer), id, sizeof id);
        } else {
            header->flags |= 8;
            header->bytes = 0;
        }
    } else header->bytes = 0;
    header->name_length = 0;
    return bytes;
}

static long message_call(const word *r, thread_range valid, int fd, struct object *o) {
    int receive = r[8] == 212;
    if (o->kind != DISPLAY && o->kind != PEER) return -88;
    if (r[2] & ~(receive ? 0x40000040ul : 0x4040ul)) return -95;
    struct linux_message header;
    if (!valid(r[1], sizeof header, 0) || (receive && !valid(r[1], sizeof header, 1))) return -14;
    memcpy(&header, (void *)r[1], sizeof header);
    if ((!receive && (header.name || header.name_length)) || header.bytes > 65536) return -22;
    if (o->domain && !receive && header.bytes) return -95;
    if (header.bytes && !valid(header.control, header.bytes, receive)) return -14;
    struct request req;
    long rc = vectors(&req, valid, header.vec, header.count);
    if (rc) return rc;
    if (!req.total || req.total > (1 << 20)) return -22;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (o->resolver && !receive) {
        if (!accessible(&req, valid, 0)) return -14;
        return name_query(o, &req);
    }
#endif
    struct rights rights = {0};
    if (!receive) {
        rc = outgoing(&header, &rights, o);
        if (rc) return rc;
    }
    word token = slots[fd - FIRST].generation;
    for (;;) {
        if (slots[fd - FIRST].generation != token) return -9;
        if (!accessible(&req, valid, receive) ||
            (receive && (!valid(r[1], sizeof header, 1) ||
                         (header.bytes && !valid(header.control, header.bytes, 1))))) return -14;
        struct msghdr msg = {.msg_iov = req.vec, .msg_iovlen = req.count};
        rc = receive ? incoming(o, &msg, &header, (int)r[2]) : transmit(o, &msg, &rights);
        if (rc >= 0 && receive) memcpy((void *)r[1], &header, sizeof header);
        if (rc != -11) {
            if (rc > 0) {
                struct pollfd ready_fd = {o->handle, receive ? POLLIN : POLLOUT, 0};
                if (poll(&ready_fd, 1, 0) == 0) refresh(o, receive ? IN : OUT);
                else notify();
            }
            return rc;
        }
        refresh(o, receive ? IN : OUT);
        if ((r[2] & 0x40) || (o->flags & NB)) return -11;
        signal_pending();
        struct survey s = {.until = UINT64_MAX, .count = 1};
        s.fds[0] = (struct pollfd){o->handle, receive ? POLLIN : POLLOUT, 0};
        rc = wait_survey(&s);
        if (rc) return rc;
    }
}
