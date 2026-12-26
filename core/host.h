// SPDX-License-Identifier: GPL-2.0-only
#pragma once
typedef unsigned long word;
void console(const char *s, int n);
unsigned long long clock_ns(void);
void fail(const char *s) __attribute__((noreturn));
void puts_host(const char *s);
void hex(word n);
void linux_start(void *arena, word bytes);
void linux_start_hosted(void *arena, word bytes);
void linux_stop(void);
word switch_count(void);
long lkl_syscall(long nr, long *args);
long linux_syscall(long nr, long *args);

enum { STREAM_OPEN = 1, STREAM_FD };
long stream_call(const word *, int (*)(word, word, int), long (*)(unsigned char *));
int check_stream(void);
long shell_call(const word *, int (*)(word, word, int), long (*)(unsigned char *),
                void (*)(int, const char *, int));
