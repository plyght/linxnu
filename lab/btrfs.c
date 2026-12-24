#include "btrfs.h"

enum {
    FSID = 32, BYTENR = 48, FLAGS = 56, MAGIC = 64, GENERATION = 72,
    ROOT = 80, CHUNK_ROOT = 88, LOG_ROOT = 96, LOG_TRANSID = 104, TOTAL = 112,
    USED = 120, DEVICES = 136, SECTOR = 144, NODE = 148, STRIPE = 156,
    COMPAT = 172, COMPAT_RO = 180, INCOMPAT = 188, CSUM_TYPE = 196, LOG_LEVEL = 200,
    DEVICE_ID = 201, DEVICE_SIZE = 209, DEVICE_USED = 217, DEVICE_SECTOR = 233,
    DEVICE_TYPE = 237, DEVICE_UUID = 267, DEVICE_FSID = 283,
    WRITTEN = 1, FREE_SPACE_TREE = 3, BASE_FEATURES = 0x361, DEFAULT_SUBVOL = 2, ZSTD = 1 << 4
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

static int tree_address(unsigned long offset) {
    return offset && !(offset % 4096) && offset <= BTRFS_SAMPLE_BYTES - 16384;
}

int btrfs_sample(const unsigned char *primary, const unsigned char *mirror, unsigned long bytes) {
    if (!primary || !mirror || bytes != BTRFS_SAMPLE_BYTES) return 0;
    if (le(primary + BYTENR, 8) != BTRFS_PRIMARY || le(mirror + BYTENR, 8) != BTRFS_MIRROR ||
        !equal(primary + FSID, mirror + FSID, 16) ||
        !equal(primary + FLAGS, mirror + FLAGS, BTRFS_SUPER_SIZE - FLAGS)) return 0;
    if (le(primary + CSUM_TYPE, 2) || !checksum(primary) || !checksum(mirror)) return 0;
    static const unsigned char zero[16];
    unsigned long features = le(primary + INCOMPAT, 8);
    unsigned long sector = le(primary + SECTOR, 4);
    unsigned long optional = ZSTD;
#ifdef LINXNU_ROOT
    if ((sector != 4096 && sector != 16384) ||
        le(primary + ROOT, 8) % sector || le(primary + CHUNK_ROOT, 8) % sector) return 0;
    optional |= DEFAULT_SUBVOL;
#else
    if (sector != 4096) return 0;
#endif
    return equal(primary + MAGIC, (const unsigned char *)"_BHRfS_M", 8) &&
           le(primary + FLAGS, 8) == WRITTEN && le(primary + GENERATION, 8) &&
           le(primary + ROOT, 8) != le(primary + CHUNK_ROOT, 8) &&
           tree_address(le(primary + ROOT, 8)) && tree_address(le(primary + CHUNK_ROOT, 8)) &&
           !le(primary + LOG_ROOT, 8) && !le(primary + LOG_TRANSID, 8) && !primary[LOG_LEVEL] &&
           le(primary + TOTAL, 8) == bytes && le(primary + USED, 8) <= bytes &&
           le(primary + DEVICES, 8) == 1 && le(primary + DEVICE_ID, 8) == 1 &&
           le(primary + DEVICE_SIZE, 8) == bytes && le(primary + DEVICE_USED, 8) <= bytes &&
           !le(primary + DEVICE_TYPE, 8) && !equal(primary + FSID, zero, 16) &&
           !equal(primary + DEVICE_UUID, zero, 16) &&
           equal(primary + FSID, primary + DEVICE_FSID, 16) &&
           le(primary + DEVICE_SECTOR, 4) == sector &&
           le(primary + NODE, 4) == 16384 && le(primary + STRIPE, 4) == sector &&
           !le(primary + COMPAT, 8) && le(primary + COMPAT_RO, 8) == FREE_SPACE_TREE &&
           (features & ~optional) == BASE_FEATURES;
}
