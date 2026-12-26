#if defined(__linux__) && defined(WAYLAND_EGL) && defined(LINXNU_CLIENT_EGL)
#include "../wayland/egl.c"
#include <assert.h>
#include <sys/socket.h>
#include <unistd.h>

extern void *wl_display_connect_to_fd(int);
extern void wl_display_disconnect(void *);

int main(void) {
    int pair[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    void *display = wl_display_connect_to_fd(pair[0]);
    assert(display);
    struct lx_image *image = &direct.images[1];
    union arg request[] = {{.obj = NULL}};
    image->callback = marshal(display, 0, callback_interface, version(display), 0, request);
    assert(image->callback);
    void *original = image->callback;
    w.frames = 9;
    direct.done = 8;
    direct.released = 9;
    image->sequence = 9;
    assert(!retire_callback());
    pipeline = 1;
    image->busy = 1;
    assert(!retire_callback());
    image->busy = 0;
    direct.pending = 1;
    assert(!retire_callback());
    direct.pending = 0;
    direct.released = 8;
    assert(!retire_callback());
    direct.released = 9;
    direct.done = 7;
    assert(!retire_callback());
    direct.done = 8;
    image->sequence = 8;
    assert(!retire_callback());
    image->sequence = 9;
    w.failed = 1;
    assert(!retire_callback());
    w.failed = 0;
    assert(original == image->callback && retire_callback());
    assert(!image->callback && !retire_callback() && direct.done == 8 && direct.released == 9);
    wl_display_disconnect(display);
    assert(!close(pair[1]));
    puts("PASS only an unreported final callback on a fully released client can be retired");
    return 0;
}
#endif
