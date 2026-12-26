#pragma once

enum { DESKTOP_CONTROLLER, DESKTOP_CLIENT, DESKTOP_SESSION };

int desktop_winit_start(void);
int desktop_winit_stop(void);
int desktop_winit_refresh(const char *);
int desktop_winit_control(const char *, int);

#ifdef LINXNU_WINDOW
enum { LX_WAIT_METAL = 1, LX_WAIT_LINK = 2 };

struct lx_delivery {
    unsigned waiting;
    int offscreen;
    unsigned long long eager, linked, hidden, cancelled, bypassed;
};

static inline int lx_delivery_start(struct lx_delivery *s, int eager, int drawable) {
    if (s->waiting || !drawable) return 0;
    s->offscreen = 0;
    s->waiting = LX_WAIT_METAL;
    if (eager) {
        s->waiting |= LX_WAIT_LINK;
        ++s->eager;
    } else ++s->linked;
    return 1;
}

static inline int lx_delivery_retire(struct lx_delivery *s, int closing) {
    if (s->waiting) return 0;
    s->waiting = LX_WAIT_METAL;
    s->offscreen = 1;
    if (closing) ++s->cancelled;
    else ++s->hidden;
    return 1;
}

static inline int lx_delivery_suspend(struct lx_delivery *s) {
    if (!(s->waiting & LX_WAIT_LINK)) return 0;
    ++s->bypassed;
    return 1;
}

static inline int lx_delivery_finish(struct lx_delivery *s, unsigned event) {
    if (!(s->waiting & event)) return 0;
    s->waiting &= ~event;
    return !s->waiting;
}

struct lx_output;
int desktop_winit_view(const struct lx_output *);
int desktop_linux_main(int, char **);
#endif
