#include "events_rights.h"

static int check_peer(void) {
    struct sockaddr_un name = {.sun_family = AF_UNIX, .sun_path = "/tmp/wayland-99"};
    int server = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (server < 0 || bind(server, (struct sockaddr *)&name, sizeof name) || listen(server, 2)) return 103;
    int first = accept4(server, NULL, NULL, SOCK_CLOEXEC);
    int second = accept4(server, NULL, NULL, SOCK_CLOEXEC);
    if (first < 0 || second < 0 || unlink(name.sun_path) || close(server)) return 104;
    int pool = -1;
    if (!take_fd(second, NULL, 'a', 1) || !take_fd(first, NULL, 'b', 1) ||
        !take_fd(first, &pool, 'c', 1) || !take_fd(first, NULL, 'd', 1) ||
        !take_fd(first, NULL, 'e', 0) || !take_fd(first, NULL, 'f', 1) ||
        !take_fd(first, NULL, 'g', 1)) return 105;
    struct stat st;
    if (pool < 0 || fcntl(pool, F_GETFD) != FD_CLOEXEC || fstat(pool, &st) ||
        st.st_size != 64 || !S_ISREG(st.st_mode) || ftruncate(pool, 63) != -1 ||
        errno != EPERM || ftruncate(pool, 65) != -1 || errno != EPERM ||
        fallocate(pool, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, 0, 64) != -1 || errno != EPERM ||
        pass_fd(first, pool, 'x') || errno != EPERM) return 106;
    unsigned char *pixels = mmap(NULL, 64, PROT_READ | PROT_WRITE, MAP_SHARED, pool, 0);
    if (pixels == MAP_FAILED || memcmp(pixels, "rgb", 4) || close(pool)) return 107;
    memcpy(pixels, "bgr", 4);
    if (munmap(pixels, 64)) return 108;
    const char key[] = "xkb_keymap {};";
    int fd = memfd_create("guest-keymap", MFD_ALLOW_SEALING | MFD_CLOEXEC);
    if (fd < 0 || write(fd, key, sizeof key) != sizeof key || pass_fd(first, fd, 'x') ||
        errno != EPERM || fcntl(fd, F_ADD_SEALS, F_SEAL_SEAL | F_SEAL_WRITE |
                                F_SEAL_GROW | F_SEAL_SHRINK)) return 109;
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair) || pass_fd(pair[0], fd, 'x') || errno != EPERM ||
        close(pair[0]) || close(pair[1]) || !pass_fd(first, fd, 'h')) return 110;
    int legacy = open("/tmp", O_TMPFILE | O_RDWR | O_CLOEXEC, 0600);
    if (legacy < 0 || fcntl(legacy, F_GETFD) != FD_CLOEXEC || fstat(legacy, &st) ||
        !S_ISREG(st.st_mode) || st.st_nlink || st.st_size || pass_fd(first, legacy, 'x') ||
        errno != EPERM || ftruncate(legacy, (1 << 20) + 1) || pass_fd(first, legacy, 'x') ||
        errno != EPERM || ftruncate(legacy, 0) || write(legacy, key, sizeof key) != sizeof key) return 112;
    int alias = dup(legacy);
    if (alias < 0 || pass_fd(first, legacy, 'x') || errno != EPERM || close(alias)) return 113;
    void *map = mmap(NULL, sizeof key, PROT_READ | PROT_WRITE, MAP_SHARED, legacy, 0);
    if (map == MAP_FAILED || pass_fd(first, legacy, 'x') || errno != EPERM ||
        munmap(map, sizeof key) || !pass_fd(first, legacy, 'k') ||
        pwrite(legacy, key, sizeof key, 0) != -1 || errno != EPERM ||
        ftruncate(legacy, 0) != -1 || errno != EPERM || close(legacy)) return 114;
    char ack;
    if (read(first, &ack, 1) != 1 || ack != 'y' || !pass_fd(second, fd, 'i') || close(fd) ||
        read(first, &ack, 1) != 1 || ack != 'z' || close(first) || close(second)) return 111;
    return 0;
}
