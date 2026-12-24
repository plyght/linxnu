// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "host.h"
// A bounded system-call gate. The backend cannot see an EL0 pointer.
struct gate {
    long (*invoke)(long, long *);
    int (*copy_out)(const void *, word, word);
};
long dispatch(const struct gate *, word nr, word arg0);
// For the built-in probe only. The general gate remains limited to two calls.
long probe_request(const struct gate *, int (*copy_in)(void *,word,word), const word *);
