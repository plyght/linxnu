#include "btrfs.h"
#ifdef LINXNU_ROOT
#include "../core/volume.h"
#endif

enum {
    FSID = 32, BYTENR = 48, FLAGS = 56, MAGIC = 64, GENERATION = 72,
    ROOT = 80, CHUNK_ROOT = 88, LOG_ROOT = 96, LOG_TRANSID = 104, TOTAL = 112,
    USED = 120, DEVICES = 136, SECTOR = 144, NODE = 148, STRIPE = 156,
    COMPAT = 172, COMPAT_RO = 180, INCOMPAT = 188, CSUM_TYPE = 196, LOG_LEVEL = 200,
    DEVICE_ID = 201, DEVICE_SIZE = 209, DEVICE_USED = 217, DEVICE_SECTOR = 233,
    DEVICE_TYPE = 237, DEVICE_UUID = 267, DEVICE_FSID = 283, METADATA_UUID = 571,
    WRITTEN = 1, FREE_SPACE_TREE = 3, BLOCK_GROUP_TREE = 1 << 3,
    BASE_FEATURES = 0x361, DEFAULT_SUBVOL = 2, ZSTD = 1 << 4, HAS_METADATA_UUID = 1 << 10
};

static unsigned long le(const unsigned char *p, unsigned n) {
    unsigned long x = 0;
    while (n) x = (x << 8) | p[--n];
    return x;
}

static int equal(const unsigned char *a, const unsigned char *b, unsigned n) {
    for (unsigned i = 0; i < n; ++i)
        if (a[i] != b[i]) return 0;
    return 1;
}

static int checksum(const unsigned char *p) {
    for (unsigned i = 4; i < FSID; ++i)
        if (p[i]) return 0;
    unsigned crc = ~0u;
    for (unsigned i = FSID; i < BTRFS_SUPER_SIZE; ++i) {
        crc ^= p[i];
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ ((0u - (crc & 1u)) & 0x82f63b78u);
    }
    return le(p, 4) == ~crc;
}

static int tree_address(unsigned long offset, unsigned long bytes) {
    return offset && !(offset % 4096) && offset <= bytes - 16384;
}

static int valid_mirror(const unsigned char *primary, const unsigned char *mirror,
                        unsigned long offset) {
    return le(mirror + BYTENR, 8) == offset && equal(primary + FSID, mirror + FSID, 16) &&
           equal(primary + FLAGS, mirror + FLAGS, BTRFS_SUPER_SIZE - FLAGS) && checksum(mirror);
}

static int valid_primary(const unsigned char *primary, unsigned long bytes) {
    if (le(primary + BYTENR, 8) != BTRFS_PRIMARY || le(primary + CSUM_TYPE, 2) ||
        !checksum(primary)) return 0;
    static const unsigned char zero[16];
    unsigned long compat_ro = le(primary + COMPAT_RO, 8);
    unsigned long features = le(primary + INCOMPAT, 8);
    unsigned long sector = le(primary + SECTOR, 4);
    unsigned long optional = ZSTD;
    const unsigned char *tree_id = primary + FSID;
#ifdef LINXNU_ROOT
    if ((sector != 4096 && sector != 16384) || bytes % sector ||
        le(primary + ROOT, 8) % sector || le(primary + CHUNK_ROOT, 8) % sector) return 0;
    optional |= DEFAULT_SUBVOL | HAS_METADATA_UUID;
    if (features & HAS_METADATA_UUID) {
        tree_id = primary + METADATA_UUID;
        if (equal(tree_id, zero, 16) || equal(tree_id, primary + FSID, 16)) return 0;
    }
    compat_ro &= ~(unsigned long)BLOCK_GROUP_TREE;
#else
    if (sector != 4096) return 0;
#endif
    return equal(primary + MAGIC, (const unsigned char *)"_BHRfS_M", 8) &&
           le(primary + FLAGS, 8) == WRITTEN && le(primary + GENERATION, 8) &&
           le(primary + ROOT, 8) != le(primary + CHUNK_ROOT, 8) &&
           tree_address(le(primary + ROOT, 8), bytes) &&
           tree_address(le(primary + CHUNK_ROOT, 8), bytes) &&
           !le(primary + LOG_ROOT, 8) && !le(primary + LOG_TRANSID, 8) && !primary[LOG_LEVEL] &&
           le(primary + TOTAL, 8) == bytes && le(primary + USED, 8) <= bytes &&
           le(primary + DEVICES, 8) == 1 && le(primary + DEVICE_ID, 8) == 1 &&
           le(primary + DEVICE_SIZE, 8) == bytes && le(primary + DEVICE_USED, 8) <= bytes &&
           !le(primary + DEVICE_TYPE, 8) && !equal(primary + FSID, zero, 16) &&
           !equal(primary + DEVICE_UUID, zero, 16) &&
           equal(tree_id, primary + DEVICE_FSID, 16) &&
           le(primary + DEVICE_SECTOR, 4) == sector &&
           le(primary + NODE, 4) == 16384 && le(primary + STRIPE, 4) == sector &&
           !le(primary + COMPAT, 8) && compat_ro == FREE_SPACE_TREE &&
           (features & ~optional) == BASE_FEATURES;
}

#ifdef LINXNU_ROOT
int btrfs_root(const unsigned char *primary, const struct volume_source *source) {
    if (!primary || !source || !source->read || !root_size_valid(source->length) ||
        !valid_primary(primary, source->length)) return 0;
    unsigned char mirror[BTRFS_SUPER_SIZE];
    const unsigned long positions[] = {BTRFS_MIRROR, 256ul << 30};
    for (unsigned i = 0; i < sizeof positions / sizeof *positions; i++) {
        unsigned long pos = positions[i];
        if (pos >= source->length) continue;
        if (sizeof mirror > source->length - pos ||
            source->read(source->context, pos, mirror, sizeof mirror) ||
            !valid_mirror(primary, mirror, pos)) return 0;
    }
    return 1;
}
#else
int btrfs_sample(const unsigned char *primary, const unsigned char *mirror, unsigned long bytes) {
    return primary && mirror && bytes == BTRFS_SAMPLE_BYTES && valid_primary(primary, bytes) &&
           valid_mirror(primary, mirror, BTRFS_MIRROR);
}
#endif
