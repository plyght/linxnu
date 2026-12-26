#include "server.h"
#ifdef WAYLAND_EGL
#include "egl.h"
#include <dlfcn.h>
#endif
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
#ifdef WAYLAND_EGL
    LIBRARIES = 4,
#else
    LIBRARIES = 2,
#endif
    CHANNEL = 3, LIBRARY = 4, HANDLE = LIBRARY+LIBRARIES, HANDLES = 16,
#if defined(LINXNU_WESTON_CLIENT) && defined(WAYLAND_EGL)
    FILES = HANDLES + LX_CLIENT_SLOTS - LX_SLOTS,
#elif defined(LINXNU_WESTON_CLIENT)
    FILES = HANDLES,
#else
    FILES = 3,
#endif
#if defined(LINXNU_WESTON_CLIENT) && defined(WAYLAND_EGL)
    APP_FILES = FILES-LX_CLIENT_SLOTS, CURSOR_RESERVE = 1 << 20,
#else
    APP_FILES = FILES, CURSOR_RESERVE = 0,
#endif
    KEYMAP = HANDLE+HANDLES
};
extern unsigned char ash_text[] __asm__("_ash_text");
extern unsigned char ash_text_end[] __asm__("_ash_text_end");
extern unsigned char ash_data[] __asm__("_ash_data");
extern unsigned char ash_data_end[] __asm__("_ash_data_end");
extern unsigned char client[] __asm__("_wayland_client");
extern unsigned char client_data[] __asm__("_wayland_client_data");
extern unsigned char ffi[] __asm__("_wayland_ffi");
extern unsigned char ffi_data[] __asm__("_wayland_ffi_data");
#ifdef WAYLAND_EGL
extern unsigned char win[] __asm__("_wayland_window");
extern unsigned char win_data[] __asm__("_wayland_window_data");
extern unsigned char cursor[] __asm__("_wayland_cursor");
extern unsigned char cursor_data[] __asm__("_wayland_cursor_data");
#endif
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
    {"/usr/lib/libffi.so.8", "libffi.so.8", ffi, ffi_data, -1, NEW},
#ifdef WAYLAND_EGL
    {"/usr/lib/libwayland-egl.so.1", "libwayland-egl.so.1", win, win_data, -1, NEW},
    {"/usr/lib/libwayland-cursor.so.0", "libwayland-cursor.so.0", cursor, cursor_data, -1, NEW}
#endif
};

static struct backing {
    int fd;
    dev_t device;
    ino_t inode;
    word size, mapped, capacity;
    void *mapping;
    int used, sealed, transferred;
} files[FILES], *handles[HANDLES];

static int pair[2], closed, sent, keymap;
static const char *option;
static struct lx_output output;
#ifndef LINXNU_WESTON_CLIENT
static int compositor_result;
#endif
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
        if (files[i].mapping && inside(p, n, (word)files[i].mapping, files[i].mapped)) return 1;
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

#ifdef LINXNU_WESTON_CLIENT
static _Noreturn void reject_pool(void) {
    fputs("Wayland client rejected pool transfer\n",stderr);
    _exit(70);
}

static int available(struct backing *file) {
    if (file->mapping) return 0;
    for (int i = 0; i < HANDLES; ++i) if (handles[i] == file) return 0;
    if (file->fd >= 0) close(file->fd);
    *file = (struct backing){.fd=-1};
    return 1;
}
#endif

static long shared_file(const word *r) {
    if (r[1] != 3 || !valid(r[0],1,0)) return -22;
    for (int i = 0; i < APP_FILES; ++i) {
#ifdef LINXNU_WESTON_CLIENT
        if (files[i].used && !available(files+i)) continue;
#else
        if (files[i].used) continue;
#endif
        long fd = duplicate(files+i,0);
        if (fd >= 0) files[i].used = 1;
        return fd;
    }
#ifdef LINXNU_WESTON_CLIENT
    reject_pool();
#else
    return -24;
#endif
}

#include "pool.h"

#ifdef LINXNU_WESTON_CLIENT
static int request_pool(struct backing *file, uint32_t size, uint32_t reserve, int frame) {
    if (file->fd >= 0) {
        if (size < file->size || size > file->capacity) return 0;
        file->size = size;
        return 1;
    }
    uint32_t capacity = size < reserve ? reserve : size;
    word total = capacity;
    for (int i = 0; i < FILES; ++i) total += files[i].capacity;
    if (total > 2*LIMIT) return 0;
    struct stat st;
    const char *mode = getenv("LINXNU_METAL_UPLOAD");
    uint32_t request = capacity;
    if (frame && mode && !strcmp(mode,"verify")) request |= LX_FRAME_REQUEST;
    int fd = lx_pool_request(pair[1],request,&st);
    if (fd < 0) {
        fprintf(stderr,"Wayland buffer request failed for %u bytes (errno %d)\n",capacity,errno);
        return 0;
    }
    for (int i = 0; i < FILES; ++i)
        if (files[i].fd >= 0 && st.st_dev == files[i].device && st.st_ino == files[i].inode) goto invalid;
    file->fd = fd;
    file->size = size;
    file->capacity = capacity;
    file->device = st.st_dev;
    file->inode = st.st_ino;
    return 1;
invalid:
    fputs("Wayland received a duplicate backing file\n",stderr);
    close(fd);
    return 0;
}
#endif

static long shared_op(const word *r, struct backing *file) {
    if (r[8] == 57) {
        handles[r[0]-HANDLE] = NULL;
        return 0;
    }
    if (r[8] == 25) {
        if (r[1] == 1030) return duplicate(file,r[2]);
        if (r[1] == 2 && r[2] == 1) return 0;
        if (r[1] == 1033 && (r[2] == 2 || r[2] == 3)) {
            if (file->sealed & 1) return -1;
            file->sealed |= r[2];
            return 0;
        }
    }
    if (r[8] == 47 && !r[1] && !r[2] && r[3] && r[3] <= LIMIT) {
#ifdef LINXNU_WESTON_CLIENT
        if (!request_pool(file,(uint32_t)r[3],CURSOR_RESERVE,0)) reject_pool();
        return 0;
#else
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
#endif
    }
    return -22;
}

static long map(const word *r) {
    if (r[4] >= LIBRARY && r[4] < LIBRARY+LIBRARIES) return map_library(r);
    word size = r[1];
    if (r[0] || !size || size > LIMIT || r[5]) return -22;
    if ((int)r[4] == -1) return memory_call(r);
    struct backing *file = backing(r[4]);
    if (file && r[2] == 3 && r[3] == 1 && (file->sealed & 2) && file->size == size && !file->mapping) {
        void *p = mmap(NULL,size,PROT_READ|PROT_WRITE,MAP_SHARED,file->fd,0);
        if (p == MAP_FAILED) return -12;
        file->mapping = p;
        file->mapped = size;
        return (long)p;
    }
    return -13;
}

static long unmap(const word *r) {
    word p = r[0], n = r[1];
    if (!p || !n) return -22;
    for (int i = 0; i < FILES; ++i) {
        if ((word)files[i].mapping != p || files[i].mapped != n) continue;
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

static int receive_keymap(struct msghdr *msg, word control, word *bytes) {
    int fd;
    if (!receive_fd(msg,&fd)) return 0;
    if (fd < 0) {
        *bytes = 0;
        return 1;
    }
#ifdef LINXNU_WESTON_CLIENT
    int ok = !keymap && lx_confirm_keymap(pair[1],fd);
#else
    struct stat actual, expected;
    int ok = output.key && !fstat(output.keymap,&expected) && !fstat(fd,&actual) &&
             expected.st_dev == actual.st_dev && expected.st_ino == actual.st_ino &&
             !actual.st_size && !actual.st_nlink;
#endif
    close(fd);
    uint32_t rights[] = {20,0,1,1,KEYMAP,0};
    if (!ok || keymap || *bytes < sizeof rights || !valid(control,sizeof rights,1)) return 0;
    memcpy((void *)control,rights,sizeof rights);
    *bytes = sizeof rights;
    keymap = 1;
    return 1;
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
#ifdef LINXNU_WESTON_CLIENT
    struct backing *exported = NULL;
#endif
    if (reading) {
        msg.msg_control = control.bytes;
        msg.msg_controllen = sizeof control.bytes;
    } else if (header.bytes) {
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
#ifdef LINXNU_WESTON_CLIENT
            if (file->transferred || exported) return -9;
            exported = file;
#endif
            memcpy((char *)CMSG_DATA(c)+off,&file->fd,sizeof(int));
        }
    }
    int flags = r[2] & 64 ? MSG_DONTWAIT : 0;
#ifdef MSG_NOSIGNAL
    if (!reading) flags |= MSG_NOSIGNAL;
#endif
    ssize_t count = reading ? recvmsg(pair[0],&msg,flags) : sendmsg(pair[0],&msg,flags);
    if (count < 0) {
        long error = io_error();
        if (error != -11 && error != -4)
            fprintf(stderr,"Wayland %s failed %ld\n",reading ? "receive" : "send",error);
        return error;
    }
    if (reading) {
        if (!receive_keymap(&msg,header.control,&header.bytes)) {
            fputs("Wayland keymap transfer failed\n",stderr);
            return -5;
        }
        header.flags = 0;
        memcpy((void *)r[1],&header,sizeof header);
    } else if (header.bytes && count) {
#ifdef LINXNU_WESTON_CLIENT
        if (!exported) return -5;
        exported->transferred = 1;
#endif
        ++sent;
    }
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
    if ((r[0] != 1 && r[0] != 2) || r[2] > 16 || !valid(r[1],r[2]*16,0)) return -9;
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
    case 64:
        if (r[0] != 1 && r[0] != 2) return -9;
        if (r[2] > 4096 || !valid(r[1],r[2],0)) return -14;
        return (long)fwrite((void *)r[1],1,r[2],stderr);
    case 135: {
        static word blocked;
        if (r[3] != sizeof(word)) return -22;
        word mask=0;
        if (r[1]) {
            if (!valid(r[1],sizeof mask,0)) return -14;
            memcpy(&mask,(void *)r[1],sizeof mask);
            if (r[0] > 2) return -22;
        }
        if (r[2]) {
            if (!valid(r[2],sizeof blocked,1)) return -14;
            memcpy((void *)r[2],&blocked,sizeof blocked);
        }
        if (r[1]) {
            if (r[0] == 0) blocked |= mask;
            if (r[0] == 1) blocked &= ~mask;
            if (r[0] == 2) blocked = mask;
            blocked &= ~((1ul<<8)|(1ul<<18));
        }
        return 0;
    }
    case 101: {
        if (!valid(r[0],16,0) || (r[1] && !valid(r[1],16,1))) return -14;
        struct timespec ts;
        memcpy(&ts,(void*)r[0],sizeof ts);
        if (ts.tv_sec || ts.tv_nsec < 0 || ts.tv_nsec > 100000000) return -22;
        struct timespec left;
        if (!nanosleep(&ts,&left)) return 0;
        if (errno != EINTR) return -22;
        if (r[1]) memcpy((void *)r[1],&left,sizeof left);
        return -4;
    }
    case 66: return log_vectors(r);
    case 73: return wait_socket(r);
    case 96: case 113: case 172: case 178: return dispatch(r,valid,NULL,NULL);
    case 211: case 212: return !closed && r[0] == CHANNEL ? messages(r) : -9;
    case 214: case 216: case 233: return memory_call(r);
    case 215: return unmap(r);
    case 222: return map(r);
    case 226: return protect(r);
    case 279: return shared_file(r);
    case 25: case 47: case 57: case 63: case 80:
        if (r[0] == KEYMAP && keymap == 1 && r[8] == 57) {
            keymap = 2;
            return 0;
        }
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
#ifdef WAYLAND_EGL
    const char *name = "/usr/bin/weston-simple-egl";
#else
    const char *name = "/usr/bin/weston-simple-shm";
#endif
    const char *strings[] = {name,"WAYLAND_SOCKET=3","XDG_RUNTIME_DIR=/","HOME=/",option};
    word a[5] = {0};
    for (int i = 0; i < 5 && strings[i]; ++i) {
        size_t n = strlen(strings[i])+1;
        cursor -= n;
        memcpy(cursor,strings[i],n);
        a[i] = (word)cursor;
    }
    const word initial[] = {
        option ? 2u : 1u,a[0],a[4],0,a[1],a[2],a[3],0,
        3,(word)ash_text+64,4,56,5,ash_text[56],6,PAGE,7,(word)distro_ld,9,(word)distro_entry,
        11,0,12,0,13,0,14,0,16,3,17,100,23,0,25,(word)top-16,31,a[0],0,0
    };
    word *sp = (word *)(((word)cursor-sizeof initial) & ~15ul);
    if (option) memcpy(sp,initial,sizeof initial);
    else {
        memcpy(sp,initial,2*sizeof(word));
        memcpy(sp+2,initial+3,sizeof initial-3*sizeof(word));
    }
    long status = enter_ash(sp);
    int ok = !status && closed && sent && distro_relro == 3 && (keymap == 2 || (!keymap && !output.key));
    for (int i = 0; i < LIBRARIES; ++i) {
        if (libraries[i].fd >= 0) call(57,libraries[i].fd,0,0,0);
        if (libraries[i].state != PROTECTED) ok = 0;
    }
    for (int i = 0; i < HANDLES; ++i) if (handles[i]) ok = 0;
    for (int i = 0; i < FILES; ++i) if (files[i].mapping) ok = 0;
    if (!ok) fprintf(stderr,"Wayland exit %ld, closed %d, transfers %d, RELRO %u, libraries %d/%d, keymap %d\n",
                     status,closed,sent,distro_relro,libraries[0].state,libraries[1].state,keymap);
    return !ok;
}

#ifndef LINXNU_WESTON_CLIENT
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
#endif

static unsigned long long clock_ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) abort();
    return 1000000000ull*t.tv_sec + t.tv_nsec;
}

static void log_line(const char *s, int n) {
    if (n > 0) fwrite(s,1,(size_t)n,stderr);
}

#ifndef LINXNU_WESTON_CLIENT
static int private_file(void) {
    char path[] = "/tmp/.linxnu-wayland.XXXXXX";
    int fd = mkstemp(path);
    struct stat st;
    if (fd < 0) return -1;
    if (unlink(path) || fcntl(fd,F_SETFD,FD_CLOEXEC) || fstat(fd,&st) ||
        !S_ISREG(st.st_mode) || st.st_nlink || st.st_uid != geteuid()) {
        close(fd);
        return -1;
    }
    return fd;
}
#endif

static int session(void) {
    int result = -1;
    word bytes = 96ul << 20;
    void *arena = calloc(1,bytes);
    void *region = mmap(NULL,STACK+3*PAGE,PROT_NONE,MAP_ANON|MAP_PRIVATE,-1,0);
    for (int i = 0; i < FILES; ++i) files[i].fd = -1;
    if (!arena || region == MAP_FAILED) goto done;
    stack = (unsigned char *)(((word)region+2*PAGE-1) & ~(word)(PAGE-1));
    if (mprotect(stack,STACK,PROT_READ|PROT_WRITE)) goto done;
#ifndef LINXNU_WESTON_CLIENT
    for (int i = 0; i < FILES; ++i) {
        struct stat st;
        files[i].fd = private_file();
        if (files[i].fd < 0 || fstat(files[i].fd,&st)) goto done;
        files[i].device = st.st_dev;
        files[i].inode = st.st_ino;
    }
    if (output.key) {
        output.keymap = private_file();
        if (output.keymap < 0) goto done;
    }
#endif
    if (fcntl(pair[0],F_SETFD,FD_CLOEXEC) || fcntl(pair[1],F_SETFD,FD_CLOEXEC)) goto done;
#ifdef SO_NOSIGPIPE
    int on = 1;
    if (setsockopt(pair[0],SOL_SOCKET,SO_NOSIGPIPE,&on,sizeof on) ||
        setsockopt(pair[1],SOL_SOCKET,SO_NOSIGPIPE,&on,sizeof on)) goto done;
#endif
#ifdef LINXNU_WESTON_CLIENT
    if (linxnu_run(arena,bytes,log_line,clock_ns,execute) > 0) result = 0;
#else
    pthread_t thread;
    if (pthread_create(&thread,NULL,compositor,NULL)) goto done;
    long switches = linxnu_run(arena,bytes,log_line,clock_ns,execute);
    shutdown(pair[0],SHUT_WR);
    if (pthread_join(thread,NULL)) abort();
    if (switches > 0 && !compositor_result) result = 0;
#endif
done:
    close(pair[0]);
    close(pair[1]);
    if (output.keymap >= 0) close(output.keymap);
    for (int i = 0; i < FILES; ++i) {
        if (files[i].mapping) munmap(files[i].mapping,files[i].mapped);
        if (files[i].fd >= 0) close(files[i].fd);
    }
    memory_reset();
    if (region != MAP_FAILED) munmap(region,STACK+3*PAGE);
    free(arena);
    return result;
}

#ifdef LINXNU_WESTON_CLIENT
int main(int argc, char **argv) {
    (void)argv;
    if (argc != 1 || !lx_unnamed_socket(STDIN_FILENO,SOCK_STREAM) ||
        !lx_unnamed_socket(STDOUT_FILENO,SOCK_STREAM)) return 2;
    pair[0] = STDIN_FILENO;
    pair[1] = STDOUT_FILENO;
    output.keymap = -1;
#ifdef WAYLAND_EGL
#ifdef __APPLE__
    int ready = lx_metal_start();
    if (ready) return ready;
    int result = session();
    return !lx_metal_finish() || result;
#else
    struct lx_library lib = {dlopen("libEGL.so.1",RTLD_NOW|RTLD_LOCAL),
                             dlopen("libGLESv2.so.2",RTLD_NOW|RTLD_LOCAL)};
    if (!lx_egl_init(lib,NULL,NULL)) return 1;
    return session() != 0 || !lx_egl_ok();
#endif
#else
    return session() != 0;
#endif
}
#else
int lx_run(const struct lx_output *target, const char *argument) {
    if (!target || !target->present || target->allowed || output.present) return -1;
    if (argument && strcmp(argument,"-v") && strcmp(argument,"-f")) return -1;
    option = argument;
    if (socketpair(AF_UNIX,SOCK_STREAM,0,pair)) return -1;
    output = *target;
    output.allowed = allowed;
    output.keymap = -1;
    return session();
}
#endif

#ifdef WAYLAND_EGL
void lx_drop_connection(void) {
    shutdown(pair[0],SHUT_RDWR);
}

int lx_frame_pool(size_t bytes, void **mapping) {
    if (!bytes || bytes > LIMIT || !mapping) return -1;
#ifdef LINXNU_WESTON_CLIENT
    struct backing *file = files+APP_FILES;
    while (file < files+FILES && file->used) ++file;
    uint32_t reserve = 0;
#ifdef __APPLE__
    reserve = (uint32_t)((bytes+PAGE-1)&~(size_t)(PAGE-1));
#endif
    if (file == files+FILES || !request_pool(file,(uint32_t)bytes,reserve,1)) return -1;
#else
    struct backing *file = files+FILES-1;
    if (file->used || file->mapping || ftruncate(file->fd,bytes)) return -1;
#endif
    void *p = mmap(NULL,bytes,PROT_READ|PROT_WRITE,MAP_SHARED,file->fd,0);
    if (p == MAP_FAILED) return -1;
#if defined(__APPLE__) && defined(LINXNU_WESTON_CLIENT)
    lx_metal_register(p,file->fd,file->capacity);
#endif
    file->used = 1;
    file->sealed = 3;
    file->size = file->mapped = bytes;
    file->mapping = p;
    *mapping = p;
    return duplicate(file,0);
}

int lx_release_pool(int fd) {
    struct backing *file = backing(fd);
#ifdef LINXNU_WESTON_CLIENT
    if (!file || file < files+APP_FILES) return -1;
#else
    if (file != files+FILES-1) return -1;
#endif
    if (!file->mapping) return -1;
#if defined(__APPLE__) && defined(LINXNU_WESTON_CLIENT)
    lx_metal_unregister(file->mapping);
#endif
    if (munmap(file->mapping,file->mapped)) return -1;
    handles[fd-HANDLE] = NULL;
    file->mapping = NULL;
    file->used = 0;
#ifdef LINXNU_WESTON_CLIENT
    if (!available(file)) return -1;
#endif
    return 0;
}
#endif
