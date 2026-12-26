#pragma once

#if defined(LINXNU_ROOT) && defined(LINXNU_DURABILITY)
#error Incompatible volume modes
#endif
#if defined(LINXNU_PERSISTENCE) && !defined(LINXNU_ROOT)
#error Writable mounts require root discovery
#endif
#if defined(LINXNU_DURABILITY) || defined(LINXNU_PERSISTENCE)
#define LINXNU_BLOCK_WRITES
#endif

typedef unsigned long volume_word;
typedef int (*volume_read_fn)(void *, volume_word, void *, volume_word);

struct volume_source {
    volume_read_fn read;
    void *context;
    volume_word length;
#ifdef LINXNU_BLOCK_WRITES
    int (*write)(void *, volume_word, const void *, volume_word);
    int (*sync)(void *);
#endif
#ifdef LINXNU_PERSISTENCE
    int preflight;
#endif
};

enum partition_kind { PARTITION_OTHER, PARTITION_DATA, PARTITION_ARM64_ROOT };

struct volume_range {
    volume_word start;
    volume_word length;
    enum partition_kind kind;
};

enum volume_format {
    VOLUME_UNKNOWN,
#ifdef LINXNU_DURABILITY
    VOLUME_EXT4 = 3,
#elif defined(LINXNU_PERSISTENCE)
    VOLUME_EXT4 = 9,
#elif defined(LINXNU_ROOT)
    VOLUME_EXT4 = 5,
#else
    VOLUME_EXT4,
#endif
    VOLUME_BTRFS
};

int linux_partition(const struct volume_source *, unsigned int, const unsigned char *,
                    struct volume_range *);
int ext4_clean(const unsigned char *, volume_word);

#ifdef LINXNU_ROOT
static inline int root_size_valid(volume_word bytes) {
    _Static_assert(sizeof(volume_word) == 8, "Root images require 64-bit offsets");
    return bytes >= (128ul << 20) && bytes <= (2ul << 40) && !(bytes % 4096);
}

int mount_linux_root(enum volume_format);
int unmount_linux_home(void);
#ifdef LINXNU_PERSISTENCE
int mount_writable_root(void);
#endif
#endif
