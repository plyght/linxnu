#define _GNU_SOURCE
#include "winit.h"
#include "events.h"
#include "channel.h"
#include "../wayland/egl.h"
#include "../wayland/pool.h"
#include "../wayland/server.h"
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>

extern int guest_memfd_create(const char *, unsigned) __asm__("_lx_guest_memfd_create");
extern int guest_ftruncate(int, long) __asm__("_lx_guest_ftruncate");
extern void *guest_mmap(void *, size_t, int, int, int, long) __asm__("_lx_guest_mmap");
extern int guest_munmap(void *, size_t) __asm__("_lx_guest_munmap");
extern int guest_close(int) __asm__("_lx_guest_close");

static struct lx_output output;
static const struct lx_output *window;
_Atomic(uint32_t) desktop_millihertz __asm__("_lx_mode_millihertz") = 60000;
static int server = -1, result = -1, pool = -1;
static void *mapping;
static size_t mapped;
static unsigned frames;
static pthread_t service;
static int input[2] = {-1, -1};
static int control = -1;
static int mode, managing;
static pthread_t controller;
enum { MAX_CLIENTS = 16 };
static struct connection {
    int active, client, channel;
    unsigned pools;
    atomic_int done;
    pthread_t allocator;
} connections[MAX_CLIENTS];
extern const char keymap[] __asm__("_lx_keymap");
extern const char keymap_end[] __asm__("_lx_keymap_end");

#ifdef LINXNU_WINDOW
int desktop_winit_view(const struct lx_output *view) {
    if (window || !view || !view->present || !view->width || !view->height || !view->millihertz ||
        socketpair(AF_UNIX, SOCK_DGRAM, 0, input)) return -1;
    int fd = fcntl(input[1], F_DUPFD_CLOEXEC, 3);
    if (fd < 0) {
        close(input[0]);
        close(input[1]);
        input[0] = input[1] = -1;
        return -1;
    }
    window = view;
    desktop_millihertz = view->millihertz < 120000 ? view->millihertz : 120000;
    return fd;
}
#endif

int desktop_winit_refresh(const char *name) {
    if (!name) return 0;
    uint32_t rate = !strcmp(name, "60") ? 60000 : !strcmp(name, "120") ? 120000 : 0;
    if (!rate || (window && rate > window->millihertz)) return 0;
    desktop_millihertz = rate;
    return 1;
}

int desktop_winit_control(const char *name, int requested) {
    control = desktop_channel(name);
    mode = requested;
    return control >= 0;
}

static void *provide_pools(void *context) {
    struct connection *c = context;
    int channel = c->channel, client = c->client;
    const char *stage;
    for (;;) {
        stage = "request";
        uint32_t length;
        union { struct cmsghdr align; unsigned char bytes[CMSG_SPACE(sizeof(int))]; } data = {0};
        struct iovec io = {&length, 1};
        struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = data.bytes,
                             .msg_controllen = sizeof data.bytes};
        ssize_t received;
        do received = recvmsg(channel, &msg, 0); while (received < 0 && errno == EINTR);
        if (!received || (received < 0 && errno == ECONNRESET)) break;
        int key;
        if (received < 0) goto failed;
        if (!receive_fd(&msg, &key)) {
            errno = EPROTO;
            goto failed;
        }
        if (key >= 0) {
            stage = "keymap";
            int ok = *(unsigned char *)&length == 'K' && desktop_wayland_keymap(client, key);
            close(key);
            if (!ok) {
                errno = EPROTO;
                goto failed;
            }
            stage = "keymap acknowledgement";
            if (!lx_pool_tag(channel, 'K', -1)) goto disconnected;
            continue;
        }
        stage = "pool size";
        size_t offset = 1;
        while (offset < sizeof length) {
            ssize_t n = recv(channel, (char *)&length + offset, sizeof length - offset, 0);
            if (n < 0 && errno == EINTR) continue;
            if (!n) errno = ECONNRESET;
            if (n <= 0) goto failed;
            offset += (size_t)n;
        }
        int fd = length & LX_FRAME_REQUEST ? desktop_wayland_frame_pool(client, length & ~LX_FRAME_REQUEST) :
                                             desktop_wayland_pool(client, length);
        if (fd < 0) {
            fprintf(stderr, "Wayland buffer allocation failed (%d)\n", fd);
            stage = "allocation";
            goto failed;
        }
        stage = "pool reply";
        int ok = lx_pool_tag(channel, 'P', fd);
        int error = errno;
        close(fd);
        if (!ok) {
            errno = error;
            goto disconnected;
        }
        ++c->pools;
    }
finished:
    if (mode == DESKTOP_SESSION) shutdown(client, SHUT_WR);
    atomic_store(&c->done, 1);
    return NULL;
disconnected:
    if (mode == DESKTOP_SESSION && (errno == EPIPE || errno == ECONNRESET || errno == ENOTCONN)) {
        fprintf(stderr, "Wayland client disconnected during %s after %u pools (errno %d)\n", stage, c->pools, errno);
        goto finished;
    }
failed:
    fprintf(stderr, "Wayland allocator stopped during %s after %u pools (errno %d)\n", stage, c->pools, errno);
    shutdown(channel, SHUT_RDWR);
    if (mode == DESKTOP_SESSION) shutdown(client, SHUT_WR);
    atomic_store(&c->done, 1);
    return (void *)1;
}

static int retire(struct connection *c) {
    void *status;
    if (!atomic_load(&c->done)) shutdown(c->channel, SHUT_RDWR);
    if (pthread_join(c->allocator, &status)) return 0;
    close(c->channel);
    desktop_wayland_disconnect(c->client);
    fprintf(stderr, "Wayland client shared %u pools\n", c->pools);
    c->active = 0;
    return !status && (mode == DESKTOP_SESSION || c->pools);
}

static int attach_client(void) {
    struct connection *c = NULL;
    for (int i = 0; i < MAX_CLIENTS; ++i) {
        struct connection *candidate = &connections[i];
        if (candidate->active && atomic_load(&candidate->done) && !retire(candidate)) return 0;
        if (!candidate->active && !c) c = candidate;
    }
    if (!c) {
        fputs("Wayland connection limit reached\n", stderr);
        return 0;
    }
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair)) return 0;
    int ok = !fcntl(pair[0], F_SETFD, FD_CLOEXEC) && !fcntl(pair[1], F_SETFD, FD_CLOEXEC);
#ifdef SO_NOSIGPIPE
    int on = 1;
    ok = ok && !setsockopt(pair[0], SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
#endif
    c->channel = pair[0];
    c->client = ok ? desktop_listener_connect(DESKTOP_WAYLAND, 0) : -1;
    if (c->client < 0) fprintf(stderr, "Wayland listener connect failed (%d)\n", c->client);
    c->pools = 0;
    atomic_store(&c->done, 0);
    ok = c->client >= 0 && !pthread_create(&c->allocator, NULL, provide_pools, c);
    if (ok) {
        c->active = 1;
        ok = desktop_share(control, 'W', c->client, pair[1]);
        if (ok && mode == DESKTOP_SESSION) ok = lx_pool_reply(control, 'R', NULL);
    } else {
        close(c->channel);
        if (c->client >= 0) desktop_wayland_disconnect(c->client);
    }
    close(pair[1]);
    return ok;
}

static int share_ipc(void) {
    int ipc = desktop_listener_connect(DESKTOP_NIRI_IPC, 0);
    if (ipc < 0) return 0;
    int ok = desktop_share(control, 'I', ipc, input[1]);
    if (ok && mode == DESKTOP_SESSION) ok = lx_pool_reply(control, 'R', NULL);
    close(ipc);
    return ok;
}

static void *manage(void *context) {
    (void)context;
    int ok = 1;
    for (;;) {
        char request;
        ssize_t n = recv(control, &request, 1, 0);
        if (n < 0 && errno == EINTR) continue;
        if (!n || (n == 1 && request == 'Q')) break;
        if (n != 1 || !(request == 'I' ? share_ipc() : request == 'W' && attach_client())) {
            ok = 0;
            break;
        }
    }
    struct lx_key_event event = {.type = LX_CLOSE};
    ssize_t n;
    do n = send(input[1], &event, sizeof event, MSG_DONTWAIT); while (n < 0 && errno == EINTR);
    if (n != sizeof event) lx_drop_connection();
    return ok ? NULL : (void *)1;
}

static int seat_file(void) {
#ifdef __linux__
    int fd = memfd_create("linxnu-seat", MFD_ALLOW_SEALING | MFD_CLOEXEC);
    if (fd < 0) return -1;
#else
    char path[] = "/tmp/.linxnu-seat.XXXXXX";
    int fd = mkstemp(path);
    if (fd < 0) return -1;
    if (unlink(path) || fcntl(fd, F_SETFD, FD_CLOEXEC)) goto failed;
#endif
    size_t n = (uintptr_t)keymap_end - (uintptr_t)keymap;
    if (!n || n > 1u << 20) goto failed;
    for (size_t done = 0; done < n;) {
        ssize_t used = write(fd, keymap + done, n - done);
        if (used < 0 && errno == EINTR) continue;
        if (used <= 0) goto failed;
        done += (size_t)used;
    }
#ifdef F_ADD_SEALS
    if (fcntl(fd, F_ADD_SEALS, F_SEAL_SEAL | F_SEAL_WRITE | F_SEAL_SHRINK | F_SEAL_GROW)) goto failed;
#endif
    if (!lseek(fd, 0, SEEK_SET)) return fd;
failed:
    close(fd);
    return -1;
}

int lx_frame_pool(size_t length, void **pixels) {
    if (!length || length > 128u << 20 || !pixels || pool >= 0) return -1;
    char name[] = "wayland-egl";
    int fd = guest_memfd_create(name, 1);
    if (fd < 0) return -1;
    if (!guest_ftruncate(fd, (long)length)) {
        void *area = guest_mmap(NULL, length, 3, 1, fd, 0);
        if (area != MAP_FAILED) {
            *pixels = mapping = area;
            mapped = length;
            pool = fd;
            return fd;
        }
    }
    guest_close(fd);
    return -1;
}

int lx_release_pool(int fd) {
    if (fd < 0 || fd != pool || guest_munmap(mapping, mapped) || guest_close(fd)) return -1;
    mapping = NULL;
    mapped = 0;
    pool = -1;
    return 0;
}

void lx_drop_connection(void) {
    if (server >= 0) shutdown(server, SHUT_RDWR);
}

static int capture(const struct lx_frame *frame) {
#ifdef __APPLE__
    if (!lx_metal_capture(frame->image, frame->width, frame->height)) return -1;
#else
    const uint32_t *pixels = lx_egl_capture(frame->image);
    size_t count = (size_t)frame->width * frame->height;
    uint32_t header[] = {frame->width, frame->height, frame->format, frame->scale};
    if (!pixels || fwrite(header, sizeof header, 1, stdout) != 1 ||
        fwrite(pixels, sizeof *pixels, count, stdout) != count) return -1;
#endif
    return fflush(stdout) ? -1 : 0;
}

static int present(void *context, const struct lx_frame *frame) {
    (void)context;
    if (!frame->image || (!window && mode != DESKTOP_SESSION &&
        (frame->width != output.width || frame->height != output.height))) return -1;
    int status = window ? window->present(window->context, frame) : capture(frame);
    if (status < 0) return -1;
    ++frames;
    if (control < 0) return window ? status : 1;
    if (frames == 1) {
        if (!share_ipc() || (mode == DESKTOP_CLIENT && !attach_client())) return -1;
        if (mode == DESKTOP_SESSION) {
            if (pthread_create(&controller, NULL, manage, NULL)) return -1;
            managing = 1;
        }
    }
    return mode == DESKTOP_SESSION || window ? status : frames >= 3;
}

static uint32_t stamp(void *context) {
    (void)context;
    return (uint32_t)((uint64_t)frames * 1000000 / desktop_millihertz);
}

static uint32_t key(void *context) {
    (void)context;
    return 0;
}

static void *run(void *context) {
    (void)context;
    result = lx_serve(server, &output);
    shutdown(server, SHUT_RDWR);
    return NULL;
}

int desktop_winit_start(void) {
#ifdef __APPLE__
    if (lx_metal_start()) return 0;
#else
    struct lx_library lib = {dlopen("libEGL.so.1", RTLD_NOW | RTLD_LOCAL),
                             dlopen("libGLESv2.so.2", RTLD_NOW | RTLD_LOCAL)};
    if (!lx_egl_open(lib, NULL, NULL)) return 0;
#endif
    int fd = seat_file();
    if (fd < 0) return 0;
    if (!window && socketpair(AF_UNIX, SOCK_DGRAM, 0, input)) {
        close(fd);
        return 0;
    }
    output = (struct lx_output){1024, 768, desktop_millihertz, NULL, desktop_wayland_allowed, present,
                                stamp, key, NULL, fd, lx_egl_targets(1), input[0]};
    if (output.targets && (window || mode == DESKTOP_SESSION)) output.targets->millihertz = &desktop_millihertz;
    if (window) {
        output.width = window->width;
        output.height = window->height;
        output.context = window->context;
        output.timestamp = window->timestamp;
        output.fullscreen = window->fullscreen;
    } else if (mode == DESKTOP_SESSION) output.timestamp = NULL;
    if (fcntl(input[0], F_SETFD, FD_CLOEXEC) || fcntl(input[1], F_SETFD, FD_CLOEXEC) ||
        !output.targets || desktop_wayland_pair(&server) != 64 || !desktop_wayland_import(fd) ||
        pthread_create(&service, NULL, run, NULL)) {
        close(input[0]);
        close(input[1]);
        close(fd);
        if (server >= 0) close(server);
        return 0;
    }
    return 1;
}

int desktop_winit_stop(void) {
    desktop_wayland_stop();
    if (pthread_join(service, NULL)) return 0;
    int client_ok = mode != DESKTOP_CLIENT || connections[0].active;
    if (managing) {
        void *status;
        shutdown(control, SHUT_RDWR);
        if (pthread_join(controller, &status) || status) client_ok = 0;
    }
    for (int i = 0; i < MAX_CLIENTS; ++i)
        if (connections[i].active && !retire(&connections[i])) client_ok = 0;
    close(output.keymap);
    close(input[0]);
    close(input[1]);
    if (control >= 0) close(control);
    close(server);
    server = -1;
    fprintf(stderr, "Niri display server=%d frames=%u\n", result, frames);
#ifdef __APPLE__
    int ok = lx_metal_finish();
#else
    int ok = lx_egl_ok();
#endif
    int complete = mode == DESKTOP_SESSION ? managing && frames :
                   window ? frames > 0 : frames == (control < 0 ? 1u : 3u);
    return ok && client_ok && !result && complete && pool < 0;
}
