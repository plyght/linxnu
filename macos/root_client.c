#include "session.h"
#include "../core/host.h"
#include "../wayland/server.h"
#include <pthread.h>
#include <stdio.h>
#include <string.h>

static int channel = -1;
static struct packet request;
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;

int root_client_start(int fd) {
    if (channel >= 0 || fd < 3 || !lx_unnamed_socket(fd, SOCK_STREAM)) return -1;
    channel = fd;
    return 0;
}

int root_client_profile(long uid, struct session_profile *profile) {
    if (pthread_mutex_lock(&mutex)) return -1;
    int rc = session_profile(channel, uid, profile);
    pthread_mutex_unlock(&mutex);
    return rc;
}

void console(const char *message, int length) {
    if (length > 0) fwrite(message, 1, (size_t)length, stderr);
}

static slot translate_flags(slot flags) {
    return (flags & ~0740000ul) | ((flags & 0140000) << 2) | ((flags & 0600000) >> 2);
}

static long disposition(const long *a) {
    static slot current[3];
    slot next[3];
    if (a[0] != 7 || a[3] != 8) return -22;
    if (a[1]) {
        memcpy(next, (const void *)a[1], sizeof next);
        if (next[0] > 1 && (next[0] & 3)) return -13;
        if (next[1] & ~0x58000004ul) return -95;
    }
    if (a[2]) memcpy((void *)a[2], current, sizeof current);
    if (a[1]) memcpy(current, next, sizeof current);
    return 0;
}

static int append_path(struct packet *p, const char *path) {
    if (!path) return -14;
    size_t n = strnlen(path, SESSION_PATH);
    if (n == SESSION_PATH || n + 1 > sizeof p->bytes - p->size) return -36;
    memcpy(p->bytes + p->size, path, n + 1);
    p->size += n + 1;
    return 0;
}

static long exchange(struct packet *p, long destination, slot length, int counted) {
    if (length > SESSION_IO) return -22;
    if (length && !destination) return -14;
    long rc = session_exchange(channel, p, -1);
    if (rc < 0) return p->size ? -5 : rc;
    if (counted) {
        if ((slot)rc > length) return -5;
        length = (slot)rc;
    } else if (length && rc) return -5;
    if (p->size != length) return -5;
    if (length) memcpy((void *)destination, p->bytes, length);
    return rc;
}

long root_client_digests(slot token, slot length, unsigned char *data, size_t size) {
    if (channel < 0 || token >= SESSION_MAX) return -9;
    if (!size || size != session_hash_bytes(length)) return -22;
    if (!data) return -14;
    if (pthread_mutex_lock(&mutex)) return -5;
    memset(&request, 0, offsetof(struct packet, bytes));
    request.nr = SESSION_DIGEST;
    request.arg[0] = token;
    request.arg[1] = length;
    long rc = exchange(&request, (long)data, size, 0);
    pthread_mutex_unlock(&mutex);
    return rc;
}

static long read_file(struct packet *p, const long *a) {
    if (a[2] < 0) return -22;
    slot done = 0, length = (slot)a[2];
    if (length && (!a[1] || (slot)a[1] + length < (slot)a[1])) return -14;
    do {
        slot n = length - done;
        if (n > SESSION_IO) n = SESSION_IO;
        p->arg[1] = n;
        if (p->nr == 67) p->arg[2] = (slot)a[3] + done;
        p->size = 0;
        long rc = exchange(p, (slot)a[1] + done, n, 1);
        if (rc < 0) return done ? (long)done : rc;
        done += (slot)rc;
        if ((slot)rc < n || p->nr == 61) break;
    } while (done < length);
    return (long)done;
}

static long dispatch(struct packet *p, long nr, const long *a) {
    memset(p, 0, offsetof(struct packet, bytes));
    p->nr = nr;
    slot *arg = p->arg;
    int path = -1;
    long destination = 0;
    slot length = 0;
    int counted = 0;
    switch (nr) {
    case 134: return disposition(a);
    case 172: case 173: case 174: case 175: case 176: case 177: case 178: break;
    case 17:
        arg[1] = length = a[1];
        destination = a[0];
        counted = 1;
        break;
    case 113:
        arg[0] = a[0];
        destination = a[1];
        length = 16;
        break;
    case 160:
        destination = a[0];
        length = 390;
        break;
    case 23: case 50: case 57: case 82: case 83:
        arg[0] = a[0];
        break;
    case 43: case 44: case 80:
        if (nr == 43) path = 0;
        arg[0] = nr == 43 ? -100 : a[0];
        destination = a[1];
        length = nr == 80 ? 128 : 120;
        break;
    case 25:
        arg[0] = a[0];
        arg[1] = a[1];
        if (a[1] == 3) {
            long rc = exchange(p, 0, 0, 0);
            return rc < 0 ? rc : (long)translate_flags(rc);
        }
        if (a[1] != 5 && a[1] != 6) return -22;
        if (!a[2]) return -14;
        p->size = SESSION_FLOCK;
        memcpy(p->bytes, (const void *)a[2], p->size);
        if (a[1] == 5) {
            destination = a[2];
            length = p->size;
        }
        break;
    case 46: case 52: case 62:
        arg[0] = a[0];
        arg[1] = a[1];
        if (nr == 62) arg[2] = a[2];
        break;
    case 61: case 63: case 67:
        arg[0] = a[0];
        return read_file(p, a);
    case 64: case 68: {
        if ((slot)a[2] > SESSION_IO) return -22;
        if (a[2] && !a[1]) return -14;
        arg[0] = a[0];
        if (nr == 68) arg[2] = a[3];
        p->size = a[2];
        if (p->size) memcpy(p->bytes, (const void *)a[1], p->size);
        long rc = exchange(p, 0, 0, 0);
        return rc > a[2] ? -5 : rc;
    }
    case 279: case 49:
        arg[0] = nr == 279 ? a[1] : -100;
        path = 0;
        break;
    case 36: {
        int rc = append_path(p, (const char *)a[0]);
        if (rc) return rc;
        arg[0] = -100;
        arg[1] = a[1];
        path = 2;
        break;
    }
    case 437: {
        slot how[3];
        if (a[0] != -100 || a[3] != sizeof how) return -22;
        if (!a[1] || !a[2]) return -14;
        memcpy(how, (const void *)a[2], sizeof how);
        path = 1;
        if (*(const char *)a[1] != '/' || (how[0] != 04000 && how[0] != 0200000) ||
            how[1] || how[2] != 5) return -22;
        arg[0] = -100;
        arg[1] = how[0];
        arg[2] = how[2];
        break;
    }
    case 34: case 35: case 48: case 53: case 56: case 439:
        arg[0] = a[0];
        arg[1] = nr == 56 ? translate_flags(a[2]) : (slot)a[2];
        if (nr == 56 || nr == 439) arg[2] = a[3];
        path = 1;
        break;
    case 78: case 79: case 291:
        arg[0] = a[0];
        path = 1;
        if (nr == 291) {
            arg[1] = a[2];
            arg[2] = a[3];
            destination = a[4];
            length = 256;
        } else {
            arg[1] = a[3];
            destination = a[2];
            counted = nr == 78;
            length = counted ? (slot)a[3] : 128;
        }
        break;
    default: return -38;
    }
    if (path >= 0) {
        int rc = append_path(p, (const char *)a[path]);
        if (rc) return rc;
    }
    return exchange(p, destination, length, counted);
}

long lkl_syscall(long nr, long *args) {
    if (channel < 0) return -9;
    if (!args) return -14;
    if (pthread_mutex_lock(&mutex)) return -5;
    long rc = dispatch(&request, nr, args);
    pthread_mutex_unlock(&mutex);
    return rc;
}
