// SPDX-License-Identifier: GPL-2.0-only
#pragma once
// Fixed-prototype calls across the AAPCS64/Darwin boundary. The optional
// test callback can request Linux uname into a 390-byte writable buffer.
typedef long (*linux_uname_fn)(char *);
typedef long (*service_fn)(const unsigned long *, int (*)(unsigned long, unsigned long, int),
                           long (*)(unsigned char *), void (*)(int, const char *, int));
typedef long (*syscall_fn)(long, long *);
typedef int (*exercise_fn)(linux_uname_fn, service_fn, syscall_fn);
long linxnu_run(void *, unsigned long, void (*)(const char *,int),
                unsigned long long (*)(void), exercise_fn);

#ifdef LINXNU_ROOT
struct volume_selection {
    unsigned char id[16];
    unsigned long parent, start, length;
    unsigned int sector, kind;
};
#ifdef LINXNU_MEDIA_READER
unsigned long linxnu_media_identity(int, const struct volume_selection *, int);
int linxnu_lease_live(void);
int linxnu_lease_enter(void);
void linxnu_lease_leave(void);
int linxnu_lease_end(void);
#elif defined(LINXNU_DIRECT_TEST)
unsigned long linxnu_pair(int, int, const struct volume_selection *, unsigned long *);
int linxnu_pair_live(int, int, const struct volume_selection *);
#elif defined(LINXNU_ATTACHED_TEST)
unsigned long linxnu_attachment(int, const struct volume_selection *);
#endif
#endif
