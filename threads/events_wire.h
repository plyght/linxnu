#include <sys/socket.h>
#include <sys/stat.h>

enum { WAYLAND = 64 };

static int send_words(struct iovec *vec, int count, int fd) {
    struct msghdr msg = {.msg_iov = vec, .msg_iovlen = count};
    union {
        struct cmsghdr alignment;
        unsigned char bytes[CMSG_SPACE(sizeof(int))];
    } control = {0};
    if (fd >= 0) {
        msg.msg_control = control.bytes;
        msg.msg_controllen = sizeof control.bytes;
        struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
        if (!c) return 0;
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(sizeof fd);
        memcpy(CMSG_DATA(c), &fd, sizeof fd);
    }
    size_t bytes = 0;
    for (int i = 0; i < count; ++i) bytes += vec[i].iov_len;
    return sendmsg(WAYLAND, &msg, MSG_NOSIGNAL | MSG_DONTWAIT) == (ssize_t)bytes;
}

static int emit(uint32_t id, uint32_t op, const uint32_t *data, size_t n, int fd) {
    uint32_t header[] = {id, ((uint32_t)(n + 2) << 18) | op};
    struct iovec vec[] = {{header, 8}, {(void *)data, n * 4}};
    return send_words(vec, n ? 2 : 1, fd);
}

static int expect(uint32_t id, uint32_t op, int *fd) {
    uint32_t packet[64] = {0};
    size_t bytes = 8, pos = 0;
    int count = 0;
    while (pos < bytes) {
        struct pollfd wait = {WAYLAND, POLLIN, 0};
        struct timespec timeout = {3, 0};
        if (ppoll(&wait, 1, &timeout, NULL) != 1 || !(wait.revents & POLLIN)) return 0;
        struct iovec iov = {(unsigned char *)packet + pos, bytes - pos};
        union {
            struct cmsghdr alignment;
            unsigned char bytes[CMSG_SPACE(sizeof(int))];
        } control = {0};
        struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1,
                             .msg_control = control.bytes, .msg_controllen = sizeof control.bytes};
        ssize_t n = recvmsg(WAYLAND, &msg, MSG_CMSG_CLOEXEC | MSG_DONTWAIT);
        if (n <= 0 || (msg.msg_flags & (MSG_CTRUNC | MSG_TRUNC))) return 0;
        for (struct cmsghdr *c = CMSG_FIRSTHDR(&msg); c; c = CMSG_NXTHDR(&msg, c)) {
            if (!fd || ++count != 1 || c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS ||
                c->cmsg_len != CMSG_LEN(sizeof *fd)) return 0;
            memcpy(fd, CMSG_DATA(c), sizeof *fd);
        }
        pos += (size_t)n;
        if (pos == 8) {
            bytes = packet[1] >> 16;
            if (bytes < 8 || bytes > sizeof packet || bytes % 4) return 0;
        }
    }
    return packet[0] == id && (packet[1] & 65535) == op && count == !!fd;
}

static int bind_interface(uint32_t name, const char *interface, uint32_t version, uint32_t id) {
    size_t bytes = strlen(interface) + 1;
    size_t words = (bytes + 3) / 4;
    uint32_t args[32] = {name, (uint32_t)bytes};
    if (words > 28) return 0;
    memcpy(args + 2, interface, bytes);
    args[words + 2] = version;
    args[words + 3] = id;
    return emit(2, 0, args, words + 4, -1);
}

static int check_private_pages(void) {
    enum { PAGE = 16384, LENGTH = 4 * PAGE };
    int fd = memfd_create("private", MFD_CLOEXEC);
    if (fd < 0 || ftruncate(fd, LENGTH)) return 0;
    unsigned char *base = mmap(NULL, LENGTH, PROT_NONE, MAP_PRIVATE | MAP_NORESERVE, fd, 0);
    if (base == MAP_FAILED || (uintptr_t)base % PAGE ||
        mprotect(base + PAGE, 2 * PAGE, PROT_READ | PROT_WRITE)) return 0;
    memset(base + PAGE, 123, 2 * PAGE);
    unsigned char b;
    if (pread(fd, &b, 1, PAGE) != 1 || b ||
        pread(fd, base + PAGE - 1, 2, 0) != -1 || errno != EFAULT ||
        pread(fd, base + 3 * PAGE - 1, 2, 0) != -1 || errno != EFAULT ||
        pread(fd, base + PAGE, 2, 0) != 2 || base[PAGE] || base[PAGE + 2] != 123) return 0;
    int flags = MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED;
    if (mmap(base + 3 * PAGE, 2 * PAGE, PROT_NONE, flags, fd, 0) != MAP_FAILED ||
        mmap(base + 2 * PAGE, PAGE, PROT_WRITE, flags, fd, 0) != MAP_FAILED ||
        mprotect(base + 2 * PAGE, PAGE, PROT_READ | PROT_EXEC) != -1 || errno != EACCES ||
        base[2 * PAGE] != 123 || mmap(base + 2 * PAGE, PAGE, PROT_NONE, flags, fd, 0) != base + 2 * PAGE ||
        pread(fd, base + 2 * PAGE, 1, 0) != -1 || errno != EFAULT || close(fd) ||
        mprotect(base + 2 * PAGE, PAGE, PROT_READ) || base[2 * PAGE] ||
        base[2 * PAGE - 1] != 123 || munmap(base, LENGTH)) return 0;
    return 1;
}

static int check_punch(void) {
    enum { PAGE = 16384, LENGTH = 5 * PAGE + 127, START = PAGE + 17, END = 4 * PAGE + 27,
           PUNCH = FALLOC_FL_KEEP_SIZE | FALLOC_FL_PUNCH_HOLE };
    int fd = memfd_create("holes", MFD_ALLOW_SEALING | MFD_CLOEXEC);
    if (fd < 0 || ftruncate(fd, LENGTH) || fcntl(fd, F_ADD_SEALS, F_SEAL_GROW | F_SEAL_SHRINK)) return 0;
    int alias = dup(fd);
    if (alias < 0 || lseek(alias, 19, SEEK_SET) != 19 || fallocate(fd, PUNCH, 0, 1)) return 0;
    unsigned char *a = mmap(NULL, LENGTH, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    unsigned char *b = mmap(NULL, LENGTH - PAGE, PROT_READ, MAP_SHARED, alias, PAGE);
    if (a == MAP_FAILED || b == MAP_FAILED) return 0;
    memset(a, 0x53, LENGTH);
    if (fallocate(fd, PUNCH, 0, 1) || a[0] || a[1] != 0x53) return 0;
    a[0] = 0x53;
    unsigned char *copy = mmap(NULL, PAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE, alias, 2 * PAGE);
    if (copy == MAP_FAILED || copy[0] != 0x53 || copy[1] != 0x53) return 0;
    copy[0] = 0x61;
    if (b[PAGE] != 0x53 || fallocate(alias, FALLOC_FL_PUNCH_HOLE, 0, PAGE) != -1 || errno != EOPNOTSUPP ||
        fallocate(alias, PUNCH | FALLOC_FL_ZERO_RANGE, 0, PAGE) != -1 || errno != EOPNOTSUPP ||
        fallocate(fd, PUNCH, -1, 2) != -1 || errno != EINVAL ||
        fallocate(fd, PUNCH, 0, 0) != -1 || errno != EINVAL ||
        fallocate(fd, PUNCH, 0, -1) != -1 || errno != EINVAL ||
        fallocate(fd, PUNCH, INT64_MAX - 1, 2) != -1 || errno != EFBIG ||
        fallocate(alias, PUNCH, START, END - START) || copy[0] != 0x61 || copy[1] != 0x53) return 0;
    for (int i = 0; i < LENGTH; ++i) {
        unsigned char expected = i >= START && i < END ? 0 : 0x53;
        if (a[i] != expected || (i >= PAGE && b[i - PAGE] != expected)) return 0;
    }
    unsigned char bytes[2];
    struct stat st;
    if (pread(alias, bytes, 2, START - 1) != 2 || bytes[0] != 0x53 || bytes[1] ||
        pread(fd, bytes, 2, END - 1) != 2 || bytes[0] || bytes[1] != 0x53 ||
        fallocate(alias, PUNCH, LENGTH + PAGE, PAGE) || fallocate(fd, PUNCH, LENGTH - 7, PAGE) ||
        a[LENGTH - 8] != 0x53 || a[LENGTH - 7] || b[LENGTH - PAGE - 1] ||
        fstat(fd, &st) || st.st_size != LENGTH || lseek(fd, 0, SEEK_CUR) != 19) return 0;
    a[2 * PAGE] = 0x41;
    if (b[PAGE] != 0x41 || fallocate(fd, PUNCH, 2 * PAGE, PAGE) || b[PAGE] || copy[0] != 0x61 ||
        munmap(copy, PAGE) || munmap(b, LENGTH - PAGE) || munmap(a, LENGTH) ||
        fcntl(fd, F_ADD_SEALS, F_SEAL_WRITE) || fallocate(alias, PUNCH, 0, PAGE) != -1 || errno != EPERM ||
        pread(fd, bytes, 1, 0) != 1 || bytes[0] != 0x53 || close(alias) || close(fd)) return 0;
    return 1;
}

static int check_display(void) {
    if (!check_private_pages()) return 78;
    if (!check_punch()) return 79;
    if (fcntl(WAYLAND, F_SETFD, FD_CLOEXEC)) return 60;
    if (emit(1, 1, (uint32_t[]){2}, 1, 1) || errno != EBADF) return 61;
    if (!emit(1, 1, (uint32_t[]){2}, 1, -1)) return 62;
    for (int i = 0; i < 5; ++i) if (!expect(2, 0, NULL)) return 63;
    if (!bind_interface(1, "wl_compositor", 4, 3) ||
        !bind_interface(2, "wl_shm", 1, 4) ||
        !bind_interface(3, "xdg_wm_base", 1, 5) ||
        !bind_interface(5, "wl_seat", 1, 13) ||
        !expect(4, 0, NULL) || !expect(4, 0, NULL) || !expect(13, 0, NULL)) return 64;
    if (!emit(13, 1, (uint32_t[]){14}, 1, -1)) return 65;
    int keymap = -1;
    struct stat st;
    if (!expect(14, 0, &keymap) || keymap < 0 || keymap == WAYLAND ||
        fcntl(keymap, F_GETFD) != FD_CLOEXEC || fstat(keymap, &st) ||
        !S_ISREG(st.st_mode) || st.st_size || write(keymap, "x", 1) != -1 ||
        errno != EBADF || fallocate(keymap, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, 0, 1) != -1 ||
        errno != EBADF || close(keymap)) return 66;
    if (!emit(3, 0, (uint32_t[]){6}, 1, -1) ||
        !emit(5, 2, (uint32_t[]){7, 6}, 2, -1) ||
        !emit(7, 1, (uint32_t[]){8}, 1, -1) ||
        !emit(6, 6, NULL, 0, -1) || !expect(8, 0, NULL) || !expect(7, 0, NULL) ||
        !emit(7, 4, (uint32_t[]){1}, 1, -1)) return 67;
    int mem = memfd_create("linxnu-guest", MFD_ALLOW_SEALING | MFD_CLOEXEC);
    if (mem < 0 || fcntl(mem, F_ADD_SEALS, F_SEAL_SEAL | F_SEAL_SHRINK) ||
        ftruncate(mem, 2) || ftruncate(mem, 1) != -1 || errno != EPERM) return 68;
    uint32_t pixels[] = {1, 2, 3, 99, 4, 5, 6, 88};
    if (ftruncate(mem, sizeof pixels) || fstat(mem, &st) || st.st_size != sizeof pixels) return 69;
    struct statx metadata;
    if (statx(mem, "", AT_EMPTY_PATH, STATX_ALL, &metadata) || metadata.stx_size != sizeof pixels ||
        !S_ISREG(metadata.stx_mode)) return 70;
    uint32_t *map = mmap(NULL, sizeof pixels, PROT_READ | PROT_WRITE, MAP_SHARED, mem, 0);
    if (map == MAP_FAILED || ((uintptr_t)map & 16383)) return 71;
    memcpy(map, pixels, sizeof pixels);
    uint32_t copy[8];
    if (pread(mem, copy, sizeof copy, 0) != sizeof copy || memcmp(copy, pixels, sizeof copy))
        return 72;
    if (mmap(NULL, sizeof pixels, PROT_READ | PROT_EXEC, MAP_SHARED, mem, 0) != MAP_FAILED ||
        errno != EACCES) return 73;
    int duplicate = fcntl(mem, F_DUPFD_CLOEXEC, 0);
    struct iovec header = {(uint32_t[]){4, 16 << 16}, 8};
    struct iovec body = {(uint32_t[]){9, sizeof pixels}, 8};
    if (duplicate < 0 || !send_words(&header, 1, duplicate) || close(duplicate) ||
        ftruncate(mem, 4096) || !send_words(&body, 1, -1) ||
        !emit(9, 2, (uint32_t[]){4096}, 1, -1) || close(mem)) return 74;
    if (!emit(9, 0, (uint32_t[]){10, 0, 3, 2, 16, 1}, 6, -1) ||
        !emit(9, 1, NULL, 0, -1) || !expect(1, 1, NULL)) return 75;
    if (!emit(6, 1, (uint32_t[]){10, 0, 0}, 3, -1) ||
        !emit(6, 9, (uint32_t[]){0, 0, 3, 2}, 4, -1) ||
        !emit(6, 6, NULL, 0, -1) || !expect(10, 0, NULL) ||
        !expect(14, 1, NULL) || !expect(14, 4, NULL)) return 76;
    if (munmap(map, sizeof pixels) || close(WAYLAND)) return 77;
    return 0;
}
