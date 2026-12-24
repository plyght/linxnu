#pragma once

enum {
    BTRFS_SAMPLE_BYTES = 128 << 20,
    BTRFS_SUPER_SIZE = 4096,
    BTRFS_PRIMARY = 64 << 10,
    BTRFS_MIRROR = 64 << 20
};

#ifdef LINXNU_ROOT
struct volume_source;
int btrfs_root(const unsigned char *primary, const struct volume_source *);
#else
int btrfs_sample(const unsigned char *primary, const unsigned char *mirror, unsigned long bytes);
#endif
