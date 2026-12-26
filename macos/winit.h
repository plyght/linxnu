#pragma once

enum { DESKTOP_CONTROLLER, DESKTOP_CLIENT, DESKTOP_SESSION };

int desktop_winit_start(void);
int desktop_winit_stop(void);
int desktop_winit_refresh(const char *);
int desktop_winit_control(const char *, int);

#ifdef LINXNU_WINDOW
struct lx_output;
int desktop_winit_view(const struct lx_output *);
int desktop_linux_main(int, char **);
#endif
