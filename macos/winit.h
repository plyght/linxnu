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
    unsigned long long eager, retries;
};

static inline int lx_delivery_start(struct lx_delivery *s, int eager, int drawable) {
    if (s->waiting) return 0;
    if (!drawable) {
        if (eager) ++s->retries;
        return 0;
    }
    s->waiting = LX_WAIT_METAL;
    if (eager) {
        s->waiting |= LX_WAIT_LINK;
        ++s->eager;
    }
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
