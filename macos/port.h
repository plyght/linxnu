// SPDX-License-Identifier: GPL-2.0-only
#pragma once
// Fixed-prototype calls across the AAPCS64/Darwin boundary. The optional
// test callback can request Linux uname into a 390-byte writable buffer.
typedef long (*linux_uname_fn)(char *);
typedef int (*exercise_fn)(linux_uname_fn);
long linxnu_run(void *, unsigned long, void (*)(const char *,int),
                unsigned long long (*)(void), exercise_fn);
