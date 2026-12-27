#ifdef __linux__
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <linux/fs.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>

static int root_mounted, home_mounted;

static _Noreturn void finish(int ok) {
    if (home_mounted && umount("/root/home")) ok = 0;
    if (root_mounted && umount("/root")) ok = 0;
    sync();
    puts(ok ? "PASS Aurora unmounted home and root" : "FAIL Aurora boot check");
    reboot(RB_POWER_OFF);
    for (;;) pause();
}

static void need(int ok, const char *stage) {
    if (!ok) {
        printf("FAIL %s\n", stage);
        finish(0);
    }
}

static void module(const char *path) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    need(fd >= 0 && !syscall(SYS_finit_module, fd, "", 0) && !close(fd), path);
}

static void filesystem(int writable) {
    need(!mount("devtmpfs", "/dev", "devtmpfs", 0, NULL), "devtmpfs");
    need(!mount("proc", "/proc", "proc", 0, NULL), "proc");
    need(!mount("sysfs", "/sys", "sysfs", 0, NULL), "sysfs");
    module("/virtio_mmio.ko");
    module("/xor.ko");
    module("/raid6_pq.ko");
    module("/btrfs.ko");
    int fd = -1, ro = 0, sector = 0;
    uint64_t size = 0;
    for (int i = 0; i < 100 && (fd = open("/dev/vda", O_RDONLY | O_CLOEXEC)) < 0; ++i) usleep(30000);
    need(fd >= 0 && !ioctl(fd, BLKROGET, &ro) && ro == !writable && !ioctl(fd, BLKSSZGET, &sector) &&
         sector == 4096 && !ioctl(fd, BLKGETSIZE64, &size) && size == 4822401024ULL && !close(fd), "geometry");
    unsigned long flags = MS_NODEV | MS_NOSUID | MS_NOATIME | (writable ? 0 : MS_RDONLY);
    need(!mount("/dev/vda", "/root", "btrfs", flags, writable ? "subvol=root,compress=zstd:1,nodiscard" :
                "subvol=root,rescue=nologreplay"), "mount root");
    root_mounted = 1;
    need(!mount("/dev/vda", "/root/home", "btrfs", flags, writable ? "subvol=home,compress=zstd:1,nodiscard" :
                "subvol=home,rescue=nologreplay"), "mount home");
    home_mounted = 1;
}

static void document(const char *path, const char *expected, mode_t mode) {
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    struct stat st;
    char data[128];
    size_t n = strlen(expected);
    need(fd >= 0 && !fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_uid == 1100 && st.st_gid == 1101 &&
         st.st_nlink == 1 && (st.st_mode & 07777) == mode && st.st_size == (off_t)n && n <= sizeof data &&
         read(fd, data, n) == (ssize_t)n && !memcmp(data, expected, n) && !close(fd), "home file data or ownership");
}

static _Noreturn void install(void) {
    if (unshare(CLONE_NEWNS) || mount(NULL, "/", NULL, MS_PRIVATE | MS_REC, NULL) ||
        mount("/dev", "/root/dev", NULL, MS_BIND, NULL) ||
        mount("/proc", "/root/proc", NULL, MS_BIND, NULL) ||
        mount("/sys", "/root/sys", NULL, MS_BIND, NULL) ||
        mount("tmpfs", "/root/run", "tmpfs", MS_NODEV | MS_NOSUID, "mode=755") ||
        mount("tmpfs", "/root/tmp", "tmpfs", MS_NODEV | MS_NOSUID, "mode=1777") ||
        mount("tmpfs", "/root/boot", "tmpfs", MS_NODEV | MS_NOSUID, "mode=700") ||
        chroot("/root") || chdir("/")) {
        perror("Aurora first boot mounts");
        _exit(112);
    }
    umask(077);
    char *const env[] = {"PATH=/usr/bin:/bin", "HOME=/root", "USER=root", "LC_ALL=C", NULL};
    execle("/usr/bin/bash", "bash", "--noprofile", "--norc", "-eu", "-c",
           "state=/var/lib/aurora/firstboot\n"
           "test -f \"$state/pending\"; test ! -L \"$state/pending\"; test ! -e \"$state/desktop\"\n"
           "test ! -e /home/linxnu; test ! -L /home/linxnu\n"
           "mkdir /boot/omarchy\n"
           "printf 'format=1\\nphase=declined\\n' > /boot/omarchy/encrypt.state\n"
           "echo 'Aurora running desktop setup'\n"
           "/usr/lib/aurora/aurora-firstboot --attempt desktop\n"
           "test ! -e \"$state/pending\"; test ! -L \"$state/pending\"\n"
           "test \"$(cat \"$state/desktop\")\" = desktop\n"
           "echo 'Aurora creating test account'\n"
           "groupadd -g 1101 linxnu\n"
           "useradd -M -N -l -u 1100 -g 1101 -d /home/linxnu -s /usr/bin/bash linxnu\n"
           "test \"$(id -u linxnu)\" = 1100; test \"$(id -G linxnu)\" = 1101\n"
           "[[ $(passwd -S linxnu) == 'linxnu L '* ]]\n"
           "mkdir -m 0700 /home/linxnu; chown 1100:1101 /home/linxnu\n",
           "aurora-provision", (char *)NULL, env);
    _exit(113);
}

static _Noreturn void shell(const char *mode) {
    if (chroot("/root") || chdir("/home/linxnu") || setgroups(0, NULL) || setgid(1101) || setuid(1100)) _exit(110);
    umask(077);
    char *const env[] = {"PATH=/usr/bin:/bin", "HOME=/home/linxnu", "USER=linxnu", "LC_ALL=C", NULL};
    execle("/usr/bin/bash", "bash", "--noprofile", "--norc", "-eu", "-c",
           "test \"$UID\" = 1100; test \"$PWD\" = /home/linxnu\n"
           "if [ \"$1\" = provision ]; then\n"
           "  set -o noclobber\n"
           "  echo 'existing home document' > installed-note\n"
           "  exit 0\n"
           "fi\n"
           "if [ \"$1\" = vim-read ]; then\n"
           "  test \"$(cat installed-note)\" = 'edited in Aurora Vim'\n"
           "  exit 0\n"
           "fi\n"
           "test \"$(cat installed-note)\" = 'existing home document'\n"
           "if [ \"$1\" = gnome-write ]; then\n"
           "  umask 022\n"
           "  set -o noclobber\n"
           "  echo 'Afternoon notes' > notes.txt\n"
           "  exit 0\n"
           "elif [ \"$1\" = gnome-read ]; then\n"
           "  test \"$(cat notes.txt)\" = 'notes from pond'\n"
           "  exit 0\n"
           "fi\n"
           "test \"$(cat .config/pond-interface/datetime.json)\" = '{\"timeFormat\":\"24\"}'\n"
           "if [ \"$1\" = write ]; then\n"
           "  test \"$(cat shift-note.txt)\" = 'edited in mg\ncreated in bash'\n"
           "  set -o noclobber\n"
           "  echo 'created during Aurora boot' > boot-note.txt\n"
           "  echo 'updated during Aurora boot' >> shift-note.txt\n"
           "else\n"
           "  test \"$(cat boot-note.txt)\" = 'created during Aurora boot'\n"
           "  test \"$(cat shift-note.txt)\" = 'edited in mg\ncreated in bash\nupdated during Aurora boot\nback in linxnu'\n"
           "fi\n", "aurora-boot", mode, (char *)NULL, env);
    _exit(111);
}

int main(int argc, char **argv) {
    struct utsname kernel;
    if (getpid() != 1 || argc != 2) return 1;
    int gnome = !strncmp(argv[1], "gnome-", 6);
    int vim = !strcmp(argv[1], "vim-read");
    int provision = !strcmp(argv[1], "provision");
    const char *mode = argv[1] + (gnome ? 6 : vim ? 4 : 0);
    if ((!provision && strcmp(mode, "read") && strcmp(mode, "write")) ||
        uname(&kernel) || strcmp(kernel.machine, "aarch64") ||
        (strcmp(kernel.release, "7.4.0-aurora22") && (provision || strcmp(kernel.release, "7.3.0-1-100-ARCH"))) ||
        sysconf(_SC_PAGESIZE) != 16384) return 1;
    setbuf(stdout, NULL);
    int writable = !strcmp(mode, "write");
    puts("Aurora init started");
    filesystem(provision || writable);
    puts("Aurora mounted root and home");
    int status;
    if (provision) {
        pid_t child = fork();
        need(child >= 0, "first boot fork");
        if (!child) install();
        need(waitpid(child, &status, 0) == child && !status, "Aurora first boot");
        struct stat home;
        need(!lstat("/root/home/linxnu", &home) && home.st_mode == (S_IFDIR | 0700) &&
             home.st_uid == 1100 && home.st_gid == 1101, "first boot account home");
    }
    const char *note = "/root/home/linxnu/shift-note.txt", *other = "/root/home/linxnu/boot-note.txt";
    const char *editor = "/root/home/linxnu/notes.txt";
    if (writable) {
        struct stat st;
        need(lstat(gnome ? editor : other, &st) && errno == ENOENT, "existing boot note");
        if (!gnome) document(note, "edited in mg\ncreated in bash\n", 0600);
    }
    pid_t pid = fork();
    need(pid >= 0, "fork");
    if (!pid) shell(argv[1]);
    need(waitpid(pid, &status, 0) == pid && status == 0, "installed Bash");
    if (provision) {
        document("/root/home/linxnu/installed-note", "existing home document\n", 0600);
        sync();
        puts("PASS Aurora completed first boot and prepared the test home");
        finish(1);
    }
    if (vim) {
        document("/root/home/linxnu/installed-note", "edited in Aurora Vim\n", 0600);
        puts("PASS Aurora Bash read the Vim edit");
        finish(1);
    }
    if (gnome) {
        document(editor, writable ? "Afternoon notes\n" : "notes from pond\n", 0644);
        puts(writable ? "PASS Aurora Bash created the GNOME document" : "PASS Aurora Bash read the GNOME edit");
        finish(1);
    }
    document(note, writable ? "edited in mg\ncreated in bash\nupdated during Aurora boot\n" :
             "edited in mg\ncreated in bash\nupdated during Aurora boot\nback in linxnu\n", 0600);
    document(other, "created during Aurora boot\n", 0600);
    puts(writable ? "PASS Aurora Bash edited the desktop document" : "PASS Aurora Bash read the returned document");
    finish(1);
}
#endif
