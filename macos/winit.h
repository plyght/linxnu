#pragma once

enum { DESKTOP_CONTROLLER, DESKTOP_CLIENT, DESKTOP_SESSION };

int desktop_winit_start(void);
int desktop_winit_stop(void);
int desktop_winit_control(const char *, int);
