#include "volume.h"

typedef unsigned char byte;
typedef volume_word word;

enum { ENTRIES = 128, ENTRY_SIZE = 128, ARRAY_SIZE = ENTRIES * ENTRY_SIZE };

static unsigned int le32(const byte *p) {
    return p[0] | (unsigned int)p[1] << 8 | (unsigned int)p[2] << 16 | (unsigned int)p[3] << 24;
}

static word le64(const byte *p) {
    return le32(p) | (word)le32(p+4) << 32;
}

static int same(const byte *a, const byte *b, word n) {
    for (word i = 0; i < n; ++i)
        if (a[i] != b[i]) return 0;
    return 1;
}

static int zero(const byte *p, word n) {
    for (word i = 0; i < n; ++i)
        if (p[i]) return 0;
    return 1;
}

static unsigned int crc(const byte *p, word n, unsigned int polynomial) {
    unsigned int v = ~0u;
    while (n--) {
        v ^= *p++;
        for (int bit = 0; bit < 8; ++bit)
            v = (v >> 1) ^ (v & 1 ? polynomial : 0);
    }
    return v;
}

static unsigned int gpt_crc(const byte *p, word n) {
    return ~crc(p, n, 0xedb88320u);
}

static int valid_header(byte *p, word self, word peer, word table) {
    unsigned int check = le32(p + 16);
    for (int i = 16; i < 20; ++i) p[i] = 0;
    return same(p, (const byte *)"EFI PART", 8) && le32(p + 8) == 65536 &&
           le32(p + 12) == 92 && !le32(p + 20) && gpt_crc(p, 92) == check &&
           le64(p + 24) == self && le64(p + 32) == peer && !zero(p + 56, 16) &&
           le64(p + 72) == table && le32(p + 80) == ENTRIES && le32(p + 84) == ENTRY_SIZE;
}

static enum partition_kind linux_type(const byte *id) {
    static const byte data[] = {
        0xaf,0x3d,0xc6,0x0f,0x83,0x84,0x72,0x47,0x8e,0x79,0x3d,0x69,0xd8,0x47,0x7d,0xe4
    };
    static const byte root[] = {
        0x45,0xb0,0x21,0xb9,0xf0,0x1d,0xc3,0x41,0xaf,0x44,0x4c,0x6f,0x28,0x0d,0x3f,0xae
    };
    if (same(id, data, 16)) return PARTITION_DATA;
    if (same(id, root, 16)) return PARTITION_ARM64_ROOT;
    return PARTITION_OTHER;
}

int linux_partition(const struct volume_source *source, unsigned int sector, const byte *id,
                    struct volume_range *result) {
    if (!result) return 0;
    *result = (struct volume_range){0};
    if (!source || !source->read || !id || zero(id, 16) ||
        (sector != 512 && sector != 4096) || source->length % sector ||
        source->length < 2 * ARRAY_SIZE + 4 * sector) return 0;
    word last = source->length / sector - 1;
    word table_blocks = ARRAY_SIZE / sector;
    byte primary[4096], backup[4096], entries[ARRAY_SIZE], mirror[ARRAY_SIZE];
    volume_read_fn read = source->read;
    void *ctx = source->context;
    if (read(ctx, 0, primary, sector) || primary[510] != 0x55 || primary[511] != 0xaa ||
        primary[446] || primary[450] != 0xee || le32(primary + 454) != 1 ||
        le32(primary + 458) != (last > 0xffffffff ? 0xffffffff : last) ||
        !zero(primary + 462, 48)) return 0;
    if (read(ctx, sector, primary, sector) || read(ctx, last * sector, backup, sector) ||
        !valid_header(primary, 1, last, 2) ||
        !valid_header(backup, last, 1, last - table_blocks) ||
        !same(primary + 40, backup + 40, 32) || !same(primary + 80, backup + 80, 12))
        return 0;
    word first = le64(primary + 40);
    word end = le64(primary + 48);
    if (first < 2 + table_blocks || end >= last - table_blocks || first > end ||
        read(ctx, 2 * sector, entries, ARRAY_SIZE) ||
        read(ctx, (last - table_blocks) * sector, mirror, ARRAY_SIZE) ||
        !same(entries, mirror, ARRAY_SIZE) || gpt_crc(entries, ARRAY_SIZE) != le32(primary + 88))
        return 0;
    struct volume_range chosen = {0};
    for (word i = 0; i < ARRAY_SIZE; i += ENTRY_SIZE) {
        const byte *p = entries + i;
        if (zero(p, 16)) continue;
        word a = le64(p+32), b = le64(p+40);
        if (zero(p+16, 16) || a < first || b > end || b < a) return 0;
        for (word j = 0; j < i; j += ENTRY_SIZE) {
            const byte *prev = entries + j;
            if (zero(prev, 16)) continue;
            if (same(p+16, prev+16, 16) || (a <= le64(prev+40) && b >= le64(prev+32)))
                return 0;
        }
        if (!same(p+16, id, 16)) continue;
        chosen.kind = linux_type(p);
        if (chosen.kind == PARTITION_OTHER) return 0;
        chosen.start = a * sector;
        chosen.length = (b - a + 1) * sector;
    }
    *result = chosen;
    return chosen.length != 0;
}

int ext4_clean(const byte *sb, word length) {
    if (!sb || length < (1ul << 20) || length % 4096 ||
        le32(sb + 0x38) != 0x0001ef53u) return 0;
    unsigned int shift = le32(sb + 0x18);
#ifdef LINXNU_ROOT
    if (!root_size_valid(length) || shift > 4) return 0;
#else
    if (shift != 2) return 0;
#endif
    word block_size = 1024ul << shift;
    if (length % block_size || le32(sb + 0x1c) != shift || le32(sb + 0x14) != (shift == 0)) return 0;
    unsigned int compat = le32(sb + 0x5c), incompat = le32(sb + 0x60);
    unsigned int ro = le32(sb + 0x64);
    if (!(compat & 4) || (compat & ~0x103cu) || (incompat & ~0x22c2u) ||
        !(incompat & 0x40) || (ro & ~0x46bu) || !(ro & 0x400) || !le32(sb + 0xe0) ||
        le32(sb + 0xe4) || le32(sb + 0xe8) || sb[0x175] != 1 || zero(sb + 0x68, 16))
        return 0;
    word blocks = le32(sb+4) | (word)le32(sb+0x150) << 32;
    return blocks == length / block_size && ((incompat & 0x80) || !le32(sb+0x150)) &&
           crc(sb, 1020, 0x82f63b78u) == le32(sb + 1020);
}
