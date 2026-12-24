#include "server.h"
#include "../macos/port.h"
#include "../macos/address.h"
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

typedef unsigned long word;
enum {
    PAGE = 16384, STACK = 4 << 20, LIMIT = 128 << 20,
    CHANNEL = 3, LIBRARY = 4, LIBRARIES = 2, HANDLE = 6, HANDLES = 16, FILES = 3
};
extern unsigned char ash_text[] __asm__("_ash_text");
extern unsigned char ash_text_end[] __asm__("_ash_text_end");
extern unsigned char ash_data[] __asm__("_ash_data");
extern unsigned char ash_data_end[] __asm__("_ash_data_end");
extern unsigned char client[] __asm__("_wayland_client");
extern unsigned char client_data[] __asm__("_wayland_client_data");
extern unsigned char ffi[] __asm__("_wayland_ffi");
extern unsigned char ffi_data[] __asm__("_wayland_ffi_data");
extern const struct {
    word text, offset, size, pages;
} layout[LIBRARIES] __asm__("_wayland_layout");
extern long enter_ash(word *) __asm__("_enter_ash");
long ash_syscall(const word *) __asm__("_ash_syscall");
#include "../macos/distro.h"

static struct library {
    const char *path, *leaf;
    unsigned char *text, *data;
    int fd;
    enum { NEW, OPEN, TEXT, DATA, CLOSED, PROTECTED } state;
} libraries[LIBRARIES] = {
    {"/usr/lib/libwayland-client.so.0", "libwayland-client.so.0", client, client_data, -1, NEW},
    {"/usr/lib/libffi.so.8", "libffi.so.8", ffi, ffi_data, -1, NEW}
};

static struct backing {
    int fd;
    dev_t device;
    ino_t inode;
    word size;
    void *mapping;
    int used, sealed;
} files[FILES], *handles[HANDLES];

static int pair[2], closed, sent;
static struct lx_output output;
static int compositor_result;
static unsigned char *stack;
static service_fn dispatch;
static syscall_fn invoke;

static int inside(word p, word n, word base, word length) {
    return p >= base && n <= length && p - base <= length - n;
}

static int valid(word p, word n, int write_access) {
    if (inside(p, n, (word)stack, STACK)) return 1;
    if (inside(p, n, (word)ash_data, (word)ash_data_end - (word)ash_data)) {
        if (!write_access) return 1;
        if (distro_readonly(p, n)) return 0;
        for (int i = 0; i < LIBRARIES; ++i) {
            word data = (word)libraries[i].data;
            if (libraries[i].state == PROTECTED && p < data+PAGE && (p >= data || n > data-p))
                return 0;
        }
        return 1;
    }
    if (!write_access && inside(p, n, (word)ash_text, (word)ash_text_end - (word)ash_text)) return 1;
    for (int i = 0; i < FILES; ++i)
        if (files[i].mapping && inside(p, n, (word)files[i].mapping, files[i].size)) return 1;
    return memory_valid(p,n,write_access);
}

static long call(long nr, word a, word b, word c, word d) {
    long args[] = {a,b,c,d,0,0};
    return invoke(nr,args);
}

static long open_library(const word *r) {
    if ((int)r[0] != -100 || (r[2] & ~(word)(00400000|02000000))) return -13;
    for (int i = 0; i < LIBRARIES; ++i) {
        struct library *lib = libraries+i;
        size_t n = strlen(lib->path)+1;
        if (!valid(r[1],n,0) || memcmp((const void *)r[1],lib->path,n)) continue;
        if (lib->state != NEW) return -13;
        long fd = call(56,-100,(word)lib->leaf,2|64|128,0600);
        if (fd < 0) return fd;
        if (call(35,-100,(word)lib->leaf,0,0) ||
            call(64,fd,(word)lib->text,layout[i].text,0) != (long)layout[i].text ||
            call(62,fd,layout[i].offset,0,0) != (long)layout[i].offset ||
            call(64,fd,(word)lib->data,layout[i].size,0) != (long)layout[i].size ||
            call(62,fd,0,0,0)) {
            call(57,fd,0,0,0);
            return -5;
        }
        lib->fd = (int)fd;
        lib->state = OPEN;
        return LIBRARY+i;
    }
    return -2;
}

static long library_fd(const word *r) {
    struct library *lib = libraries+(r[0]-LIBRARY);
    if (lib->fd < 0) return -9;
    if (r[8] == 25 && r[1] == 2 && r[2] == 1) return call(25,lib->fd,2,1,0);
    if (r[8] == 57 && lib->state == DATA) {
        lib->state = CLOSED;
        long rc = call(57,lib->fd,0,0,0);
        lib->fd = -1;
        return rc;
    }
    if (lib->state != OPEN || (r[8] != 63 && r[8] != 80)) return -22;
    word n = r[8] == 63 ? r[2] : 128;
    if (n > 4096 || !valid(r[1],n,1)) return -14;
    return call(r[8],lib->fd,r[1],n,0);
}

static long map_library(const word *r) {
    int i = (int)r[4]-LIBRARY;
    struct library *lib = libraries+i;
    word text = (word)lib->text, data = (word)lib->data;
    if (!r[0] && r[1] == data-text+layout[i].pages && r[2] == 5 && r[3] == 2 && !r[5] &&
        lib->state == OPEN) {
        lib->state = TEXT;
        return (long)text;
    }
    if (r[0] == data && r[1] == layout[i].pages && r[2] == 3 && r[3] == 0x12 &&
        r[5] == layout[i].offset && lib->state == TEXT) {
        lib->state = DATA;
        return (long)data;
    }
    return -13;
}

static long protect(const word *r) {
    if (r[1] != PAGE || r[2] != 1) return memory_call(r);
    if (r[0] == (word)ash_data || r[0] == (word)distro_ld_data)
        return distro_protect(r[0],r[1]);
    for (int i = 0; i < LIBRARIES; ++i) {
        struct library *lib = libraries+i;
        if (r[0] != (word)lib->data || lib->state != CLOSED) continue;
        if (mprotect(lib->data,PAGE,PROT_READ)) return -12;
        lib->state = PROTECTED;
        return 0;
    }
    return memory_call(r);
}

static struct backing *backing(word fd) {
    return fd >= HANDLE && fd < HANDLE+HANDLES ? handles[fd-HANDLE] : NULL;
}

static long duplicate(struct backing *file, word minimum) {
    for (word i = 0; i < HANDLES; ++i) {
        if (i+HANDLE < minimum || handles[i]) continue;
        handles[i] = file;
        return i+HANDLE;
    }
    return -24;
}

static long shared_file(const word *r) {
    if (r[1] != 3 || !valid(r[0],1,0)) return -22;
    for (int i = 0; i < FILES; ++i) {
        if (files[i].used) continue;
        long fd = duplicate(files+i,0);
        if (fd >= 0) files[i].used = 1;
        return fd;
    }
    return -24;
}

static long shared_op(const word *r, struct backing *file) {
    if (r[8] == 57) {
        handles[r[0]-HANDLE] = NULL;
        return 0;
    }
    if (r[8] == 25) {
        if (r[1] == 1030) return duplicate(file,r[2]);
        if (r[1] == 2 && r[2] == 1) return 0;
        if (r[1] == 1033 && r[2] == 2) {
            file->sealed = 1;
            return 0;
        }
    }
    if (r[8] == 47 && !r[1] && !r[2] && r[3] && r[3] <= LIMIT && !file->mapping) {
        static const unsigned char zero[16384];
        while (file->size < r[3]) {
            word n = r[3]-file->size;
            if (n > sizeof zero) n = sizeof zero;
            ssize_t wrote = pwrite(file->fd,zero,n,file->size);
            if (wrote < 0 && errno == EINTR) continue;
            if (wrote <= 0) return -28;
            file->size += wrote;
        }
        return 0;
    }
    return -22;
}

static long map(const word *r) {
    if (r[4] >= LIBRARY && r[4] < LIBRARY+LIBRARIES) return map_library(r);
    word size = r[1];
    if (r[0] || !size || size > LIMIT || r[5]) return -22;
    if ((int)r[4] == -1) return memory_call(r);
    struct backing *file = backing(r[4]);
    if (file && r[2] == 3 && r[3] == 1 && file->sealed && file->size == size && !file->mapping) {
        void *p = mmap(NULL,size,PROT_READ|PROT_WRITE,MAP_SHARED,file->fd,0);
        if (p == MAP_FAILED) return -12;
        file->mapping = p;
        return (long)p;
    }
    return -13;
}

static long unmap(const word *r) {
    word p = r[0], n = r[1];
    if (!p || !n) return -22;
    for (int i = 0; i < FILES; ++i) {
        if ((word)files[i].mapping != p || files[i].size != n) continue;
        if (munmap((void *)p,n)) return -22;
        files[i].mapping = NULL;
        return 0;
    }
    return memory_call(r);
}

static long io_error(void) {
    if (errno == EINTR) return -4;
    if (errno == EAGAIN || errno == EWOULDBLOCK) return -11;
    if (errno == EPIPE) return -32;
    if (errno == ECONNRESET) return -104;
    return -5;
}

static long messages(const word *r) {
    struct {
        word name;
        uint32_t namelen, unused;
        word iov, count, control, bytes;
        uint32_t flags, pad;
    } header;
    int reading = r[8] == 212;
    if (!valid(r[1],sizeof header,reading)) return -14;
    memcpy(&header,(const void *)r[1],sizeof header);
    if (header.name || header.namelen || !header.count || header.count > 16 ||
        !valid(header.iov,header.count*16,0) ||
        (r[2] & ~(word)(reading ? 0x40000040 : 0x4040))) return -22;
    struct iovec iov[16];
    size_t total = 0;
    for (word i = 0; i < header.count; ++i) {
        word v[2];
        memcpy(v,(const void *)(header.iov+i*16),16);
        if (v[1] > (1 << 20)-total || (v[1] && !valid(v[0],v[1],reading))) return -14;
        total += v[1];
        iov[i].iov_base = (void *)v[0];
        iov[i].iov_len = v[1];
    }
    if (!total) return -22;
    union {
        struct cmsghdr align;
        unsigned char bytes[CMSG_SPACE(HANDLES*sizeof(int))];
    } control;
    struct msghdr msg = {.msg_iov = iov, .msg_iovlen = header.count};
    if (!reading && header.bytes) {
        struct {
            word length;
            uint32_t level, type;
        } rights;
        if (header.bytes < 20 || header.bytes > sizeof rights+4*HANDLES ||
            !valid(header.control,header.bytes,0)) return -22;
        memcpy(&rights,(const void *)header.control,sizeof rights);
        if (rights.level != 1 || rights.type != 1 || rights.length < 20 ||
            rights.length > header.bytes || rights.length % 4 ||
            (header.bytes != rights.length && header.bytes != ((rights.length+7)&~7ul))) return -22;
        unsigned bytes = (unsigned)rights.length-sizeof rights;
        memset(&control,0,sizeof control);
        msg.msg_control = control.bytes;
        msg.msg_controllen = CMSG_SPACE(bytes);
        struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
        if (!c) return -22;
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(bytes);
        for (unsigned off = 0; off < bytes; off += 4) {
            uint32_t fd;
            memcpy(&fd,(const void *)(header.control+sizeof rights+off),4);
            struct backing *file = backing(fd);
            if (!file || !file->mapping) return -9;
            memcpy((char *)CMSG_DATA(c)+off,&file->fd,sizeof(int));
        }
    }
    int flags = r[2] & 64 ? MSG_DONTWAIT : 0;
#ifdef MSG_NOSIGNAL
    if (!reading) flags |= MSG_NOSIGNAL;
#endif
    ssize_t count = reading ? recvmsg(pair[0],&msg,flags) : sendmsg(pair[0],&msg,flags);
    if (count < 0) return io_error();
    if (reading) {
        if (msg.msg_flags & (MSG_TRUNC|MSG_CTRUNC)) return -5;
        header.bytes = 0;
        header.flags = 0;
        memcpy((void *)r[1],&header,sizeof header);
    } else if (header.bytes && count) ++sent;
    return count;
}

static long wait_socket(const word *r) {
    struct {
        int fd;
        short events, ready;
    } entry;
    if (closed || r[1] != 1 || r[2] || r[3] || !valid(r[0],sizeof entry,1)) return -22;
    memcpy(&entry,(const void *)r[0],sizeof entry);
    if (entry.fd != CHANNEL || (entry.events & ~5)) return -22;
    struct pollfd p = {.fd = pair[0], .events = entry.events};
    int rc = poll(&p,1,-1);
    if (rc < 0) return io_error();
    entry.ready = p.revents;
    memcpy((void *)r[0],&entry,sizeof entry);
    return rc;
}

static long log_vectors(const word *r) {
    if (r[0] != 2 || r[2] > 16 || !valid(r[1],r[2]*16,0)) return -9;
    long total = 0;
    for (word i = 0; i < r[2]; ++i) {
        word v[2];
        memcpy(v,(const void *)(r[1]+i*16),16);
        if (!v[1]) continue;
        if (v[1] > 4096 || !valid(v[0],v[1],0)) return -14;
        if (fwrite((void *)v[0],1,v[1],stderr) != v[1]) return -5;
        total += v[1];
    }
    return total;
}

long ash_syscall(const word *r) {
    switch (r[8]) {
    case 56: return open_library(r);
    case 66: return log_vectors(r);
    case 73: return wait_socket(r);
    case 96: case 113: case 172: case 178: return dispatch(r,valid,NULL,NULL);
    case 211: case 212: return !closed && r[0] == CHANNEL ? messages(r) : -9;
    case 214: case 216: return memory_call(r);
    case 215: return unmap(r);
    case 222: return map(r);
    case 226: return protect(r);
    case 279: return shared_file(r);
    case 25: case 47: case 57: case 63: case 80:
        if (r[0] >= LIBRARY && r[0] < LIBRARY+LIBRARIES) return library_fd(r);
        if (backing(r[0])) return shared_op(r,backing(r[0]));
        if (closed || r[0] != CHANNEL) return -9;
        if (r[8] == 57) {
            closed = 1;
            shutdown(pair[0],SHUT_WR);
            return 0;
        }
        if (r[8] == 25 && r[1] == 1) return fcntl(pair[0],F_GETFD) & FD_CLOEXEC;
        if (r[8] == 25 && r[1] == 2 && r[2] == 1) return fcntl(pair[0],F_SETFD,FD_CLOEXEC);
        return -22;
    default: return -38;
    }
}

static int execute(linux_uname_fn identity, service_fn service, syscall_fn linux_call) {
    (void)identity;
    dispatch = service;
    invoke = linux_call;
    unsigned char *top = stack+STACK, *cursor = top-16;
    arc4random_buf(cursor,16);
    const char *strings[] = {"/usr/bin/weston-simple-shm","WAYLAND_SOCKET=3","XDG_RUNTIME_DIR=/","HOME=/"};
    word a[4];
    for (int i = 0; i < 4; ++i) {
        size_t n = strlen(strings[i])+1;
        cursor -= n;
        memcpy(cursor,strings[i],n);
        a[i] = (word)cursor;
    }
    const word initial[] = {
        1,a[0],0,a[1],a[2],a[3],0,
        3,(word)ash_text+64,4,56,5,ash_text[56],6,PAGE,7,(word)distro_ld,9,(word)distro_entry,
        11,0,12,0,13,0,14,0,16,3,17,100,23,0,25,(word)top-16,31,a[0],0,0
    };
    word *sp = (word *)(((word)cursor-sizeof initial) & ~15ul);
    memcpy(sp,initial,sizeof initial);
    long status = enter_ash(sp);
    int ok = !status && closed && sent && distro_relro == 3;
    for (int i = 0; i < LIBRARIES; ++i) {
        if (libraries[i].fd >= 0) call(57,libraries[i].fd,0,0,0);
        if (libraries[i].state != PROTECTED) ok = 0;
    }
    for (int i = 0; i < HANDLES; ++i) if (handles[i]) ok = 0;
    for (int i = 0; i < FILES; ++i) if (files[i].mapping) ok = 0;
    if (!ok) fprintf(stderr,"Wayland exit %ld, closed %d, transfers %d, RELRO %u, libraries %d/%d\n",
                     status,closed,sent,distro_relro,libraries[0].state,libraries[1].state);
    return !ok;
}

static int allowed(void *context, int fd) {
    (void)context;
    struct stat st;
    if (fstat(fd,&st)) return 0;
    for (int i = 0; i < FILES; ++i)
        if (st.st_dev == files[i].device && st.st_ino == files[i].inode) return 1;
    return 0;
}

static void *compositor(void *context) {
    (void)context;
    compositor_result = lx_serve(pair[1],&output);
    shutdown(pair[1],SHUT_RDWR);
    return NULL;
}

static unsigned long long clock_ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) abort();
    return 1000000000ull*t.tv_sec + t.tv_nsec;
}

static void log_line(const char *s, int n) {
    if (n > 0) fwrite(s,1,(size_t)n,stderr);
}

int lx_run(const struct lx_output *target) {
    if (!target || !target->present || target->allowed || output.present) return -1;
    if (socketpair(AF_UNIX,SOCK_STREAM,0,pair)) return -1;
    output = *target;
    output.allowed = allowed;
    int result = -1;
    word bytes = 96ul << 20;
    void *arena = calloc(1,bytes);
    void *region = mmap(NULL,STACK+3*PAGE,PROT_NONE,MAP_ANON|MAP_PRIVATE,-1,0);
    for (int i = 0; i < FILES; ++i) files[i].fd = -1;
    if (!arena || region == MAP_FAILED) goto done;
    stack = (unsigned char *)(((word)region+2*PAGE-1) & ~(word)(PAGE-1));
    if (mprotect(stack,STACK,PROT_READ|PROT_WRITE)) goto done;
    for (int i = 0; i < FILES; ++i) {
        char path[] = "/tmp/.linxnu-wayland.XXXXXX";
        int fd = files[i].fd = mkstemp(path);
        struct stat st;
        if (fd < 0 || unlink(path) || fcntl(fd,F_SETFD,FD_CLOEXEC) || fstat(fd,&st) ||
            !S_ISREG(st.st_mode) || st.st_nlink || st.st_uid != geteuid()) goto done;
        files[i].device = st.st_dev;
        files[i].inode = st.st_ino;
    }
    if (fcntl(pair[0],F_SETFD,FD_CLOEXEC) || fcntl(pair[1],F_SETFD,FD_CLOEXEC)) goto done;
#ifdef SO_NOSIGPIPE
    int on = 1;
    if (setsockopt(pair[0],SOL_SOCKET,SO_NOSIGPIPE,&on,sizeof on)) goto done;
#endif
    pthread_t thread;
    if (pthread_create(&thread,NULL,compositor,NULL)) goto done;
    long switches = linxnu_run(arena,bytes,log_line,clock_ns,execute);
    shutdown(pair[0],SHUT_WR);
    if (pthread_join(thread,NULL)) abort();
    if (switches > 0 && !compositor_result) result = 0;
done:
    close(pair[0]);
    close(pair[1]);
    for (int i = 0; i < FILES; ++i) {
        if (files[i].mapping) munmap(files[i].mapping,files[i].size);
        if (files[i].fd >= 0) close(files[i].fd);
    }
    memory_reset();
    if (region != MAP_FAILED) munmap(region,STACK+3*PAGE);
    free(arena);
    return result;
}
