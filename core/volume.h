#pragma once

typedef unsigned long volume_word;
typedef int (*volume_read_fn)(void *, volume_word, void *, volume_word);

struct volume_source {
    volume_read_fn read;
    void *context;
    volume_word length;
#ifdef LINXNU_DURABILITY
    int (*write)(void *, volume_word, const void *, volume_word);
    int (*sync)(void *);
#endif
};

struct volume_range {
    volume_word start;
    volume_word length;
};

enum volume_format {
    VOLUME_UNKNOWN,
#ifdef LINXNU_DURABILITY
    VOLUME_EXT4 = 3,
#else
    VOLUME_EXT4,
#endif
    VOLUME_BTRFS
};

int linux_partition(const struct volume_source *, unsigned int, const unsigned char *,
                    struct volume_range *);
int ext4_clean(const unsigned char *, volume_word);
