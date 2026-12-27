#include "host.h"
#include "volume.h"

#ifdef LINXNU_ROOT
enum {
    IOCTL = 29, UMOUNT = 39, MOUNT = 40, OPENAT = 56, CLOSE = 57, PREAD = 67,
    STATX = 291, OPENAT2 = 437, CWD = -100, NONBLOCK = 04000, DIRECTORY = 0200000,
    EMPTY_PATH = 0x1000, STAT_BASIC = 0x7ff, REGULAR = 0100000,
    NO_XDEV = 1, NO_MAGICLINKS = 2, NO_SYMLINKS = 4, BENEATH = 8, IN_ROOT = 16,
    READ_ONLY = 1, NO_SUID = 2, NO_DEV = 4, NO_EXEC = 8, NO_ATIME = 1024,
    GETDENTS64 = 61, FS_INFO = 0x8400941f, SUBVOL_INFO = 0x81f8943c,
    ROOT_REFS = 0xd000943d, LOOKUP_USER = 0xd000943e,
    FS_UUID = 0x80111500, BALANCE_PROGRESS = 0x84009422, DEV_REPLACE = 0xca289435,
    NOT_CONNECTED = -107, REPLACE_STATUS = 1, REPLACE_FINISHED = 2, REPLACE_CANCELED = 3,
    TOP_LEVEL = 5, ROOT_LIMIT = 64, ELF_LIMIT = 16 << 20, PATH_LIMIT = 4096
};

struct root {
    long fd;
    word id;
};

struct references {
    word first;
    struct { word tree, directory; } child[255];
    unsigned char count, padding[7];
};

struct lookup {
    word directory, tree;
    char name[256], path[3824];
};

_Static_assert(sizeof(struct references) == 4096, "BTRFS_IOC_GET_SUBVOL_ROOTREF");
_Static_assert(sizeof(struct lookup) == 4096, "BTRFS_IOC_INO_LOOKUP_USER");

static long call(long nr, long a, long b, long c, long d, long e) {
    long args[] = {a, b, c, d, e, 0};
    return lkl_syscall(nr, args);
}

static long close_file(long fd) {
    return call(CLOSE, fd, 0, 0, 0, 0);
}

static long open_inside(long root, const char *name, int directory) {
    word how[] = {
        NONBLOCK | (directory ? DIRECTORY : 0), 0,
        NO_XDEV | (directory ? BENEATH | NO_SYMLINKS : IN_ROOT | NO_MAGICLINKS)
    };
    return call(OPENAT2, root, (long)name, (long)how, sizeof how, 0);
}

static word little(const unsigned char *p, unsigned n) {
    word value = 0;
    while (n) value = value * 256 + p[--n];
    return value;
}

static word file_size(long fd, int executable) {
    unsigned char info[256];
    if (call(STATX, fd, (long)"", EMPTY_PATH, STAT_BASIC, (long)info)) return 0;
    word mode = little(info + 28, 2);
    if ((mode & 0170000) != REGULAR || (executable && !(mode & 0111))) return 0;
    return little(info + 40, 8);
}

static int read_file(long fd, void *dst, word n, word offset) {
    return call(PREAD, fd, (long)dst, n, offset, 0) == (long)n;
}

static int release_file(long fd) {
    static unsigned char data[16384];
    word size = file_size(fd, 0);
    if (!size || size > sizeof data || !read_file(fd, data, size, 0)) return 0;
    int found = 0;
    for (word start = 0; start < size;) {
        word end = start;
        while (end < size && data[end] != '\n') {
            if (!data[end]) return 0;
            ++end;
        }
        if (end - start >= 3 && data[start] == 'I' && data[start + 1] == 'D' &&
            data[start + 2] == '=') {
            word first = start + 3, last = end;
            if (first < last && (data[first] == '"' || data[first] == '\'')) {
                if (data[first++] != data[--last]) return 0;
            }
            if (found || first >= last) return 0;
            for (word j = first; j < last; ++j) {
                unsigned char c = data[j];
                if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                      c == '-' || c == '_' || c == '.')) return 0;
            }
            found = 1;
        }
        start = end + 1;
    }
    return found;
}

static int arm64_elf(long fd, char *interp) {
    unsigned char header[64], segment[56];
    word size = file_size(fd, 1);
    if (size < sizeof header || size > ELF_LIMIT || !read_file(fd, header, sizeof header, 0))
        return 0;
    const unsigned char magic[] = {127, 'E', 'L', 'F', 2, 1, 1};
    for (unsigned i = 0; i < sizeof magic; ++i)
        if (header[i] != magic[i]) return 0;
    word type = little(header + 16, 2), pc = little(header + 24, 8);
    word off = little(header + 32, 8), count = little(header + 56, 2);
    if ((type != 2 && type != 3) || (pc & 3) || little(header + 18, 2) != 183 ||
        little(header + 20, 4) != 1 || little(header + 52, 2) != sizeof header ||
        little(header + 54, 2) != sizeof segment || off < sizeof header || off > size ||
        !count || count > 128 || count * sizeof segment > size - off) return 0;
    int entry = 0;
    for (word i = 0; i < count; ++i) {
        if (!read_file(fd, segment, sizeof segment, off + i * sizeof segment)) return 0;
        word kind = little(segment, 4), pos = little(segment + 8, 8);
        word address = little(segment + 16, 8), n = little(segment + 32, 8);
        if (pos > size || n > size - pos) return 0;
        if (kind == 1) {
            if (n > little(segment + 40, 8)) return 0;
            if ((segment[4] & 1) && pc >= address && pc - address < n) entry = 1;
        } else if (kind == 3) {
            if (!interp || *interp || n < 2 || n > PATH_LIMIT ||
                !read_file(fd, interp, n, pos) || interp[0] != '/' || interp[n - 1]) return 0;
            for (word j = 0; j + 1 < n; ++j)
                if (!interp[j]) return 0;
        }
    }
    return entry;
}

static int identify(long root) {
    long fd = open_inside(root, "/etc/os-release", 0);
    if (fd == -2) fd = open_inside(root, "/usr/lib/os-release", 0);
    if (fd == -2) return 0;
    if (fd < 0) return -1;
    int valid = release_file(fd);
    if (close_file(fd) || !valid) return -1;
    static char interpreter[PATH_LIMIT];
    interpreter[0] = 0;
    fd = open_inside(root, "/bin/sh", 0);
    if (fd < 0) return -1;
    valid = arm64_elf(fd, interpreter);
    if (close_file(fd) || !valid) return -1;
    if (*interpreter) {
        fd = open_inside(root, interpreter, 0);
        if (fd < 0) return -1;
        valid = arm64_elf(fd, 0);
        if (close_file(fd) || !valid) return -1;
    }
    return 1;
}

static int tree_id(long fd, word expected, int selected) {
    word info[63] = {0};
    if (call(IOCTL, fd, SUBVOL_INFO, (long)info, 0, 0) < 0 || info[0] != expected) return 0;
#ifdef LINXNU_PERSISTENCE
    if (selected && info[36]) return 0;
#else
    (void)selected;
#endif
    return 1;
}

#ifdef LINXNU_PERSISTENCE
static int setup_complete(long root) {
    enum { PATH_ONLY = 010000000 };
    word how[] = {PATH_ONLY, 0, NO_XDEV | BENEATH | NO_SYMLINKS};
    long fd = call(OPENAT2, root, (long)"var/lib/aurora/firstboot/pending", (long)how, sizeof how, 0);
    if (fd == -2) return 1;
    if (fd >= 0) {
        close_file(fd);
        puts_host("FAIL Aurora first boot pending\n");
    }
    return 0;
}

static int maintenance_pending(long fd) {
    word balance[128] = {0}, replace[325] = {REPLACE_STATUS};
    _Static_assert(sizeof balance == ((BALANCE_PROGRESS >> 16) & 0x3fff), "BTRFS_IOC_BALANCE_PROGRESS");
    _Static_assert(sizeof replace == ((DEV_REPLACE >> 16) & 0x3fff), "BTRFS_IOC_DEV_REPLACE");
    return call(IOCTL, fd, BALANCE_PROGRESS, (long)balance, 0, 0) != NOT_CONNECTED ||
           call(IOCTL, fd, DEV_REPLACE, (long)replace, 0, 0) || replace[1] ||
           (replace[2] && replace[2] != REPLACE_FINISHED && replace[2] != REPLACE_CANCELED);
}
#endif

static word home_id;
static int home_mounted;
static int home_compression;
static char device_uuid[42];

static int same(const char *a, const char *b) {
    while (*a && *a == *b) { ++a; ++b; }
    return *a == *b;
}

static int device_name(long fd, int btrfs, char *name) {
    word info[128] = {0};
    const unsigned char *bytes = (const unsigned char *)info;
    if (btrfs) {
        if (call(IOCTL, fd, FS_INFO, (long)info, 0, 0) || info[1] != 1) return -1;
        bytes += 16;
    } else {
        if (call(IOCTL, fd, FS_UUID, (long)info, 0, 0) || bytes[0] != 16) return -1;
        ++bytes;
    }
    const char digits[] = "0123456789abcdef";
    for (int i = 0; i < 5; ++i) *name++ = "UUID="[i];
    for (int i = 0; i < 16; ++i) {
        if (i == 4 || i == 6 || i == 8 || i == 10) *name++ = '-';
        *name++ = digits[bytes[i] >> 4];
        *name++ = digits[bytes[i] & 15];
    }
    *name = 0;
    return 0;
}

#ifdef LINXNU_PERSISTENCE
static int boot_target(const char **fields, unsigned count, const char *device) {
    if (count != 6 || same(fields[0], device)) return 0;
    if (same(fields[1], "/boot")) return same(fields[2], "ext4") || same(fields[2], "vfat");
    return (same(fields[1], "/boot/efi") || same(fields[1], "/efi")) && same(fields[2], "vfat");
}
#else
static int unrelated_target(const char *target) {
    if (same(target, "none") || same(target, "swap")) return 1;
    if (*target != '/') return 0;
    for (const char *path = target; *path;) {
        const char *part = ++path;
        while (*path && *path != '/') {
            if (*path == '\\') return 0;
            ++path;
        }
        word n = (word)(path - part);
        if (!n || (n == 1 && part[0] == '.') || (n == 2 && part[0] == '.' && part[1] == '.')) return 0;
        if (part == target + 1 && n == 4 && part[0] == 'h' && part[1] == 'o' &&
            part[2] == 'm' && part[3] == 'e') return 0;
    }
    return 1;
}
#endif

enum root_layout { EXT4_ROOT, BTRFS_TOP, BTRFS_AURORA, BTRFS_ARCH, BTRFS_OTHER };

static int consume(const char **options, const char *value) {
    const char *cursor = *options;
    while (*value) if (*cursor++ != *value++) return 0;
    *options = cursor;
    return 1;
}

static void decimal_id(char *dst, word id) {
    char digits[20];
    unsigned n = 0;
    while (id) {
        digits[n++] = (char)('0' + id % 10);
        id /= 10;
    }
    while (n) *dst++ = digits[--n];
    *dst = 0;
}

static int subvolume_options(const char *options, enum root_layout layout, int home, word id, int *generated) {
    enum {
        NAME = 1, COMPRESSION = 2, RW = 4, ATIME = 8, SSD = 16, DISCARD = 32, CACHE = 64, IDENTIFIER = 128
    };
    const char *name = layout == BTRFS_ARCH ? (home ? "@home" : "@") : (home ? "home" : "root");
    unsigned seen = 0;
    int level = 0;
    for (;;) {
        unsigned option;
        if (consume(&options, "subvol=")) {
            if (*options == '/') ++options;
            if (!consume(&options, name)) return -1;
            option = NAME;
        } else if (consume(&options, "compress=zstd")) {
            if (consume(&options, ":1")) level = 1;
            else if (layout != BTRFS_ARCH) return -1;
            else {
                consume(&options, ":3");
                level = 3;
            }
            option = COMPRESSION;
        } else if (layout != BTRFS_ARCH) return -1;
        else if (consume(&options, "rw")) option = RW;
        else if (consume(&options, "relatime") || consume(&options, "noatime")) option = ATIME;
        else if (consume(&options, "ssd")) option = SSD;
        else if (consume(&options, "discard=async")) option = DISCARD;
        else if (consume(&options, "space_cache=v2")) option = CACHE;
        else if (consume(&options, "subvolid=")) {
            char expected[21];
            decimal_id(expected, id);
            if (!id || !consume(&options, expected)) return -1;
            option = IDENTIFIER;
        } else return -1;
        if (seen & option) return -1;
        seen |= option;
        if (!*options) break;
        if (*options++ != ',' || !*options) return -1;
    }
    int extended = !!(seen & RW);
    if (!(seen & NAME) || (!extended && (seen & ~(NAME | COMPRESSION))) ||
        (*generated >= 0 && *generated != extended)) return -1;
    *generated = extended;
    return level;
}

static int home_layout(char *data, word size, const char *device, enum root_layout layout, word root, word sibling) {
    unsigned roots = 0, homes = 0;
    int valid = 1, compressed = -1, generated = -1;
    for (word i = 0; i < size; ++i)
        if (!data[i]) return -1;
    data[size] = 0;
    for (char *line = data; *line;) {
        char *row = line;
        while (*line && *line != '\n') ++line;
        if (*line) *line++ = 0;
        const char *field[6];
        unsigned count = 0;
        for (;;) {
            while (*row == ' ' || *row == '\t' || *row == '\r') ++row;
            if (!*row || *row == '#') break;
            if (count == 6) return -1;
            field[count++] = row;
            while (*row && *row != ' ' && *row != '\t' && *row != '\r') ++row;
            if (*row) *row++ = 0;
        }
        if (!count) continue;
        if (count < 2) return -1;
        int home = same(field[1], "/home");
        if (!home && !same(field[1], "/")) {
#ifdef LINXNU_PERSISTENCE
            if (!boot_target(field, count, device)) return -1;
#else
            if (!unrelated_target(field[1])) return -1;
#endif
            continue;
        }
        if (home) ++homes;
        else ++roots;
        if (layout == EXT4_ROOT) {
            if (home || count != 6 || !same(field[0], device) || !same(field[2], "ext4") ||
                !(same(field[3], "defaults") || same(field[3], "rw") || same(field[3], "rw,relatime")) ||
                !same(field[4], "0") || !(same(field[5], "0") || same(field[5], "1"))) return -1;
            continue;
        }
        if (count != 6 || !same(field[0], device) || !same(field[2], "btrfs") ||
            !same(field[4], "0") || !same(field[5], "0")) {
            valid = 0;
            continue;
        }
        int mode = -1;
        if (layout == BTRFS_AURORA || layout == BTRFS_ARCH)
            mode = subvolume_options(field[3], layout, home, home ? sibling : root, &generated);
        else if (layout == BTRFS_TOP && !home && same(field[3], "defaults")) mode = 0;
        if (mode < 0 || (layout == BTRFS_AURORA && !mode) || (compressed >= 0 && mode != compressed)) valid = 0;
        compressed = mode;
    }
#ifdef LINXNU_PERSISTENCE
    if (!valid || roots > 1 || (!homes && layout == BTRFS_ARCH && (compressed > 0 || generated > 0))) return -1;
#endif
    if (!homes) return 0;
    if (!valid || roots != 1 || homes != 1) return -1;
    home_compression = compressed;
    return 1;
}

static word direct_child(long top, const char *name) {
    long fd = open_inside(top, name, 1);
    if (fd < 0) return 0;
    word info[63] = {0};
    unsigned char stat[256];
    int valid = call(IOCTL, fd, SUBVOL_INFO, (long)info, 0, 0) >= 0 &&
                info[0] >= 256 && info[33] == TOP_LEVEL && info[34] == 256 &&
                !call(STATX, fd, (long)"", EMPTY_PATH, STAT_BASIC, (long)stat) &&
                little(stat + 32, 8) == 256;
    return !close_file(fd) && valid ? info[0] : 0;
}

static int empty_directory(long fd) {
    unsigned char data[512];
    for (unsigned batch = 0; batch < 3; ++batch) {
        long bytes = call(GETDENTS64, fd, (long)data, sizeof data, 0, 0);
        if (bytes <= 0) return bytes == 0;
        for (long i = 0; i < bytes;) {
            if (bytes - i < 24) return 0;
            long length = (long)little(data + i + 16, 2);
            if (length < 24 || length > bytes - i || data[i + 19] != '.' ||
                (data[i + 20] && (data[i + 20] != '.' || data[i + 21]))) return 0;
            i += length;
        }
    }
    return 0;
}

static int find_home(long top, struct root root) {
    static char data[16385];
#ifndef LINXNU_PERSISTENCE
    if (!root.id) return 0;
#endif
    enum root_layout layout = BTRFS_OTHER;
    word sibling = 0;
    if (!root.id) layout = EXT4_ROOT;
    else if (root.id == TOP_LEVEL) layout = BTRFS_TOP;
    else if (direct_child(top, "root") == root.id) {
        if (direct_child(top, "@home")) return -1;
        layout = BTRFS_AURORA;
        sibling = direct_child(top, "home");
    } else if (direct_child(top, "@") == root.id) {
        if (direct_child(top, "home")) return -1;
        layout = BTRFS_ARCH;
        sibling = direct_child(top, "@home");
    }
#ifdef LINXNU_PERSISTENCE
    if (!setup_complete(root.fd)) return -1;
    if (root.id && (!tree_id(root.fd, root.id, 1) || maintenance_pending(top))) return -1;
#endif
    word how[] = {NONBLOCK, 0, NO_XDEV | BENEATH | NO_SYMLINKS};
    long fd = call(OPENAT2, root.fd, (long)"etc/fstab", (long)how, sizeof how, 0);
    if (fd == -2) return sibling ? -1 : 0;
    if (fd < 0) return -1;
    unsigned char stat[256];
    int valid = !call(STATX, fd, (long)"", EMPTY_PATH, STAT_BASIC, (long)stat) &&
                (little(stat + 28, 2) & 0170000) == REGULAR;
    word size = valid ? little(stat + 40, 8) : sizeof data;
    valid = size < sizeof data && read_file(fd, data, size, 0);
    if (close_file(fd) || !valid || device_name(top, !!root.id, device_uuid)) return -1;
    int split = home_layout(data, size, device_uuid, layout, root.id, sibling);
    if (split < 0 || !!sibling != split || (sibling && sibling == root.id)) return -1;
    home_id = sibling;
    return 0;
}

static int children(struct root *roots, unsigned index, unsigned *used) {
    static struct references refs;
    static struct lookup item;
    static char path[PATH_LIMIT];
    long fd = roots[index].fd;
    refs.first = 0;
    if (!tree_id(fd, roots[index].id, 0) || call(IOCTL, fd, ROOT_REFS, (long)&refs, 0, 0) ||
        refs.count > ROOT_LIMIT - *used) return -1;
    for (unsigned i = 0; i < refs.count; ++i) {
        item.directory = refs.child[i].directory;
        item.tree = refs.child[i].tree;
        if (item.tree < 256) return -1;
        item.path[0] = item.name[0] = 0;
        for (unsigned j = 0; j < *used; ++j)
            if (roots[j].id == item.tree) return -1;
        if (call(IOCTL, fd, LOOKUP_USER, (long)&item, 0, 0)) return -1;
        word m = 0, n = 0;
        while (m < sizeof item.path && item.path[m]) {
            path[m] = item.path[m];
            ++m;
        }
        while (n < sizeof item.name && item.name[n]) {
            if (item.name[n] == '/') return -1;
            path[m + n] = item.name[n];
            ++n;
        }
        if (!n || m == sizeof item.path || n == sizeof item.name || (m && path[m - 1] != '/'))
            return -1;
        path[m + n] = 0;
        long child = open_inside(fd, path, 1);
        if (child < 0) return -1;
        roots[(*used)++] = (struct root){child, item.tree};
    }
    return 0;
}

static int discover(word top, word *selected) {
    struct root roots[ROOT_LIMIT];
    long fd = call(OPENAT, CWD, (long)"/sample", DIRECTORY, 0, 0);
    if (fd < 0) return -1;
    roots[0] = (struct root){fd, top};
    unsigned used = 1, matches = 0;
    unsigned chosen = 0;
    int status = 0;
    for (unsigned i = 0; i < used; ++i) {
        if (top && children(roots, i, &used)) {
            status = -1;
            break;
        }
        int match = identify(roots[i].fd);
        if (match < 0 || (match && matches)) {
            status = -1;
            break;
        }
        if (match) {
            *selected = roots[i].id;
            chosen = i;
            ++matches;
        }
    }
    if (!status && matches == 1) status = find_home(fd, roots[chosen]);
    for (unsigned i = 0; i < used; ++i)
        if (close_file(roots[i].fd)) status = -1;
    return matches == 1 ? status : -1;
}

static long mount_id(word id, int writable, const char *path) {
    static char args[16384];
    const char *options = id ? "rescue=nologreplay,subvolid=" : "noload";
    long flags = READ_ONLY | NO_SUID | NO_DEV | NO_EXEC | NO_ATIME;
#ifdef LINXNU_PERSISTENCE
    if (writable) {
        if (!id) options = "errors=remount-ro,nodiscard";
        else if (home_id && home_compression == 1) options = "nodiscard,skip_balance,compress=zstd:1,subvolid=";
        else if (home_id && home_compression == 3) options = "nodiscard,skip_balance,compress=zstd:3,subvolid=";
        else options = "nodiscard,skip_balance,subvolid=";
        flags &= ~READ_ONLY;
    }
#else
    if (writable) return -1;
#endif
    unsigned pos = 0;
    while (*options) args[pos++] = *options++;
    decimal_id(args + pos, id);
    return call(MOUNT, (long)"/volume", (long)path, (long)(id ? "btrfs" : "ext4"),
                flags, (long)args);
}

int unmount_linux_home(void) {
    if (home_mounted && call(UMOUNT, (long)"/sample/home", 0, 0, 0, 0)) return -1;
    home_mounted = 0;
    return 0;
}

static int attach_home(long root, word selected, int writable) {
    if (!home_id) return 0;
    long target = open_inside(root, "home", 1);
    if (target < 0) return -1;
    int empty = tree_id(target, selected, 0) && empty_directory(target);
    if (close_file(target) || !empty) return -1;
    if (mount_id(home_id, writable, "/sample/home")) return -1;
    home_mounted = 1;
    long fd = call(OPENAT, CWD, (long)"/sample/home", DIRECTORY, 0, 0);
    if (fd < 0) return -1;
    char device[sizeof device_uuid];
    int valid = tree_id(fd, home_id, 1) && !device_name(fd, 1, device) && same(device, device_uuid);
    return close_file(fd) || !valid;
}

static int checked_mount(word selected, int writable) {
    if (mount_id(selected, writable, "/sample")) return -1;
    long fd = call(OPENAT, CWD, (long)"/sample", DIRECTORY, 0, 0);
    if (fd >= 0) {
        int valid = (!selected || tree_id(fd, selected, 1)) && identify(fd) == 1 &&
                    !attach_home(fd, selected, writable);
        if (!close_file(fd) && valid) return 0;
    }
    if (unmount_linux_home()) return -1;
    call(UMOUNT, (long)"/sample", 0, 0, 0, 0);
    return -1;
}

#ifdef LINXNU_PERSISTENCE
static word verified_id;
static int verified;

int mount_writable_root(void) {
    if (!verified || home_mounted) return -1;
    verified = 0;
    return checked_mount(verified_id, 1);
}
#endif

int mount_linux_root(enum volume_format format) {
    word top = format == VOLUME_BTRFS ? TOP_LEVEL : 0;
    word selected = 0;
#ifdef LINXNU_PERSISTENCE
    verified = 0;
#endif
    home_id = 0;
    home_compression = 0;
    if (home_mounted || mount_id(top, 0, "/sample")) return -1;
    int status = discover(top, &selected);
    if (status || top != selected) {
        if (call(UMOUNT, (long)"/sample", 0, 0, 0, 0) || status || !selected ||
            checked_mount(selected, 0)) return -1;
    }
#ifdef LINXNU_PERSISTENCE
    verified_id = selected;
    verified = 1;
#endif
    return 0;
}
#endif
