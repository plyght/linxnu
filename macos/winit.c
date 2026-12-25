#define _GNU_SOURCE
#include "winit.h"
#include "events.h"
#include "../wayland/egl.h"
#include "../wayland/server.h"
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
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
static int server = -1, result = -1, pool = -1;
static void *mapping;
static size_t mapped;
static unsigned frames;
static pthread_t service;
static int input[2] = {-1, -1};
static int control = -1;
static int attach, client = -1, channel = -1;
static unsigned pools;
static pthread_t allocator;
extern const char keymap[] __asm__("_lx_keymap");
extern const char keymap_end[] __asm__("_lx_keymap_end");

int desktop_winit_control(const char *name, int enable_client) {
    char *end;
    if (!name || !*name || name[strspn(name, "0123456789")]) return 0;
    long n = strtol(name, &end, 10);
    if (*end || n < 3 || n > INT_MAX || !lx_unnamed_socket((int)n, SOCK_STREAM)) return 0;
    if (fcntl((int)n, F_SETFD, FD_CLOEXEC)) return 0;
#ifdef SO_NOSIGPIPE
    int on = 1;
    if (setsockopt((int)n, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on)) return 0;
#endif
    control = (int)n;
    attach = enable_client;
    return 1;
}

static int share(int socket, char tag, int first, int second) {
    int files[] = {first, second};
    size_t size = second < 0 ? sizeof *files : sizeof files;
    union { struct cmsghdr align; unsigned char bytes[CMSG_SPACE(sizeof files)]; } data = {0};
    struct iovec io = {&tag, 1};
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = data.bytes,
                         .msg_controllen = CMSG_SPACE(size)};
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    if (!c) return 0;
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(size);
    memcpy(CMSG_DATA(c), files, size);
    int flags = MSG_DONTWAIT;
#ifdef MSG_NOSIGNAL
    flags |= MSG_NOSIGNAL;
#endif
    ssize_t n;
    do n = sendmsg(socket, &msg, flags); while (n < 0 && errno == EINTR);
    return n == 1;
}

static void *provide_pools(void *context) {
    (void)context;
    for (;;) {
        uint32_t length;
        size_t offset = 0;
        while (offset < sizeof length) {
            ssize_t n = recv(channel, (char *)&length + offset, sizeof length - offset, 0);
            if (n < 0 && errno == EINTR) continue;
            if (n < 0 || (!n && offset)) goto failed;
            if (!n) return NULL;
            offset += (size_t)n;
        }
        int fd = desktop_wayland_pool(client, length);
        if (fd < 0) goto failed;
        int ok = share(channel, 'P', fd, -1);
        close(fd);
        if (!ok) goto failed;
        ++pools;
    }
failed:
    shutdown(channel, SHUT_RDWR);
    return (void *)1;
}

static int attach_client(void) {
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair)) return 0;
    int ok = !fcntl(pair[0], F_SETFD, FD_CLOEXEC) && !fcntl(pair[1], F_SETFD, FD_CLOEXEC);
#ifdef SO_NOSIGPIPE
    int on = 1;
    ok = ok && !setsockopt(pair[0], SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
#endif
    channel = pair[0];
    if (ok) client = desktop_listener_connect(DESKTOP_WAYLAND, 0);
    ok = client >= 0 && share(control, 'W', client, pair[1]) &&
         !pthread_create(&allocator, NULL, provide_pools, NULL);
    close(pair[1]);
    if (!ok) {
        close(channel);
        if (client >= 0) desktop_wayland_disconnect(client);
        client = channel = -1;
    }
    return ok;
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

static int present(void *context, const struct lx_frame *frame) {
    (void)context;
    if (!frame->image || frame->width != output.width || frame->height != output.height) return -1;
#ifdef __APPLE__
    if (!lx_metal_capture(frame->image, frame->width, frame->height)) return -1;
#else
    const uint32_t *pixels = lx_egl_capture(frame->image);
    size_t count = (size_t)frame->width * frame->height;
    uint32_t header[] = {frame->width, frame->height, frame->format, frame->scale};
    if (!pixels || fwrite(header, sizeof header, 1, stdout) != 1 ||
        fwrite(pixels, sizeof *pixels, count, stdout) != count) return -1;
#endif
    if (fflush(stdout)) return -1;
    ++frames;
    if (control < 0) return 1;
    if (frames == 1) {
        int ipc = desktop_listener_connect(DESKTOP_NIRI_IPC, 0);
        if (ipc < 0) return -1;
        int ok = share(control, 'I', ipc, input[1]);
        close(ipc);
        if (!ok || (attach && !attach_client())) return -1;
    }
    return frames >= 3;
}

static uint32_t stamp(void *context) {
    (void)context;
    return frames * 1000 / 60;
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
    if (socketpair(AF_UNIX, SOCK_DGRAM, 0, input)) {
        close(fd);
        return 0;
    }
    output = (struct lx_output){1024, 768, 60000, NULL, desktop_wayland_allowed, present,
                                stamp, key, NULL, fd, lx_egl_targets(1), input[0]};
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
    int client_ok = !attach;
    if (channel >= 0) {
        void *status;
        shutdown(channel, SHUT_RDWR);
        if (pthread_join(allocator, &status)) return 0;
        close(channel);
        desktop_wayland_disconnect(client);
        fprintf(stderr, "Wayland client shared %u pools\n", pools);
        client_ok = !status && pools;
    }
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
    return ok && client_ok && !result && frames == (control < 0 ? 1u : 3u) && pool < 0;
}
