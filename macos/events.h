#pragma once
#include "../threads/runtime.h"

int desktop_events_start(void);
void desktop_events_reset(void);
int desktop_events_call(const unsigned long *, thread_range, long *);
int desktop_events_signal(int);
