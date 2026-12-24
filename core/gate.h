// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "host.h"
// A bounded system-call gate. The backend cannot see an EL0 pointer.
struct gate {
    long (*invoke)(long, long *);
    int (*copy_out)(const void *, word, word);
};
long dispatch(const struct gate *, word nr, word arg0);

