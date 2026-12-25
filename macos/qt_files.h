#pragma once
#include "port.h"
#include "../threads/runtime.h"

int qt_files_call(const unsigned long *r, syscall_fn ram_call, service_fn dispatch,
                  thread_range valid, long *result);
