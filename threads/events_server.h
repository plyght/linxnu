#include "../wayland/server.h"
#include <fcntl.h>
#include <pthread.h>
#include <sys/socket.h>
#include "events_client.h"

static struct lx_output output;
static int server = -1, server_result = -1;
static unsigned frames;
static pthread_t service_thread;

static int check_frame(void *context, const struct lx_frame *frame) {
    (void)context;
    if (frame->width != 3 || frame->height != 2 || frame->scale != 1 ||
        frame->format != 1 || !frame->pixels || frame->image) return -1;
    for (unsigned i = 0; i < 6; ++i) if (frame->pixels[i] != i + 1) return -1;
    ++frames;
    return 0;
}

static uint32_t no_key(void *context) {
    (void)context;
    return 0;
}

static void *run_server(void *context) {
    (void)context;
    server_result = lx_serve(server, &output);
    close(server);
    if (!server_result && !exchange_files(output.keymap)) server_result = -1;
    return NULL;
}

static int start_server(void) {
    char path[] = "/tmp/.linxnu-display-keymap.XXXXXX";
    int keymap = mkstemp(path);
    if (keymap < 0) return 0;
    if (unlink(path) || fcntl(keymap, F_SETFD, FD_CLOEXEC)) goto failed;
    output = (struct lx_output){.width = 640, .height = 480, .millihertz = 120000,
                                .present = check_frame, .key = no_key, .keymap = keymap,
                                .allowed = desktop_wayland_allowed, .events = -1};
    if (desktop_wayland_pair(&server) != 64 || !desktop_wayland_import(keymap)) goto failed;
    if (desktop_wayland_allowed(NULL, keymap)) goto failed;
    if (!pthread_create(&service_thread, NULL, run_server, NULL)) return 1;
failed:
    if (server >= 0) close(server);
    close(keymap);
    return 0;
}

static int stop_server(void) {
    desktop_wayland_stop();
    if (pthread_join(service_thread, NULL)) return 0;
    close(output.keymap);
    fprintf(stderr, "display server=%d frames=%u\n", server_result, frames);
    return !server_result && frames == 1;
}

static void *run_client(void *context) {
    (void)context;
    int fd = desktop_listener_connect(DESKTOP_NIRI_IPC, 5000);
    if (fd < 0) return (void *)1;
    int flags = 0;
#ifdef MSG_NOSIGNAL
    flags = MSG_NOSIGNAL;
#endif
    char buf[10];
    int ok = send(fd, "\"Version\"\n", sizeof buf, flags) == sizeof buf &&
             recv(fd, buf, sizeof buf, MSG_WAITALL) == sizeof buf &&
             !memcmp(buf, "\"Version\"\n", sizeof buf);
    close(fd);
    if (!ok || desktop_listener_connect(DESKTOP_WAYLAND, 10000) != -125) return (void *)1;
    return NULL;
}

static int start_client(void) {
    if (pthread_create(&service_thread, NULL, run_client, NULL)) return 0;
    int error = pthread_cancel(service_thread);
    void *status;
    if (pthread_join(service_thread, &status) || error || status != PTHREAD_CANCELED) return 0;
    return desktop_listener_connect(DESKTOP_NIRI_IPC, 0) == -2 &&
           desktop_listener_connect(DESKTOP_NIRI_IPC, 1) == -110 &&
           !pthread_create(&service_thread, NULL, run_client, NULL);
}

static int stop_client(void) {
    desktop_wayland_stop();
    void *status;
    return !pthread_join(service_thread, &status) && !status;
}
