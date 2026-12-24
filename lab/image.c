#include "host.h"

enum {
    page_size = 16384,
    image_base = 0x400000,
    image_limit = 0x800000,
    stack_top = 0x2000000,
    stack_floor = stack_top - 65536,
    max_args = 64,
    max_headers = 64,
    ph_size = 56
};

static word read_le(const unsigned char *src, unsigned n) {
    word value = 0;
    while (n) value = value * 256 + src[--n];
    return value;
}

static void store_word(unsigned char *dst, word value) {
    for (unsigned i = 0; i < 8; ++i) {
        dst[i] = (unsigned char)value;
        value >>= 8;
    }
}

static word page_up(word address) {
    return (address + page_size - 1) & ~(word)(page_size - 1);
}

int load_image(const unsigned char *elf, word size, unsigned char *memory,
               unsigned char *pages, word *entry, word *brk, word *phdr) {
    if (!elf || !memory || !pages || !entry || !brk || !phdr || size < 64) return -1;
    const unsigned char magic[] = {127, 'E', 'L', 'F', 2, 1, 1};
    for (unsigned i = 0; i < sizeof magic; ++i)
        if (elf[i] != magic[i]) return -1;
    if ((elf[7] && elf[7] != 3) || elf[8] || read_le(elf + 16, 2) != 2 ||
        read_le(elf + 18, 2) != 183 || read_le(elf + 20, 4) != 1 ||
        read_le(elf + 32, 8) != 64 || read_le(elf + 48, 4) ||
        read_le(elf + 52, 2) != 64 || read_le(elf + 54, 2) != ph_size) return -1;
    word pc = read_le(elf + 24, 8), count = read_le(elf + 56, 2);
    if (!count || count > max_headers || size < 64 + count * ph_size ||
        pc < image_base || pc >= image_limit || (pc & 3)) return -1;

    word end = image_base, table = 0;
    const unsigned char *tls = 0, *data = 0;
    int executable = 0;
    for (word i = 0; i < count; ++i) {
        const unsigned char *p = elf + 64 + i * ph_size;
        word type = read_le(p, 4), flags = read_le(p + 4, 4);
        word offset = read_le(p + 8, 8), va = read_le(p + 16, 8);
        word file = read_le(p + 32, 8), length = read_le(p + 40, 8);
        word align = read_le(p + 48, 8);
        if (offset > size || file > size - offset) return -1;
        if (type == 0 || type == 4 || type == 0x6474e552 || type == 0x6474e553)
            continue;
        if (type == 0x6474e551 && flags == 6) continue;
        if (align && ((align & (align - 1)) || ((va ^ offset) & (align - 1)))) return -1;
        if (!length || file > length || va < image_base || va >= image_limit ||
            length > image_limit - va) return -1;
        if (type == 7) {
            if (tls || flags != 4 || !align || align > page_size) return -1;
            tls = p;
            continue;
        }
        if (type != 1 || (flags != 5 && flags != 6 && flags != 4) ||
            va < end || ((va ^ offset) & (page_size - 1))) return -1;
        if (!offset && file >= 64 + count * ph_size) table = va + 64;
        if (flags == 5 && va <= pc && pc + 4 <= va + file) executable = 1;
        if (flags == 6) {
            if (data) return -1;
            data = p;
        }
        end = page_up(va + length);
    }
    if (!table || !executable || !data) return -1;
    if (tls) {
        word delta = read_le(tls + 16, 8) - read_le(data + 16, 8);
        word file = read_le(data + 32, 8), length = read_le(data + 40, 8);
        if (delta > file || read_le(tls + 32, 8) > file - delta ||
            read_le(tls + 40, 8) > length - delta ||
            read_le(tls + 8, 8) != read_le(data + 8, 8) + delta) return -1;
    }
    for (word i = 0; i < count; ++i) {
        const unsigned char *p = elf + 64 + i * ph_size;
        if (read_le(p, 4) != 1) continue;
        word offset = read_le(p + 8, 8), va = read_le(p + 16, 8);
        word file = read_le(p + 32, 8), limit = page_up(va + read_le(p + 40, 8));
        for (word j = va & ~(word)(page_size - 1); j < limit; j += page_size) {
            pages[j / page_size] = p[4];
            for (word k = 0; k < page_size; ++k) memory[j + k] = 0;
        }
        for (word j = 0; j < file; ++j) memory[va + j] = elf[offset + j];
    }
    *entry = pc;
    *brk = end;
    *phdr = table;
    return 0;
}

static word push_string(unsigned char *memory, word sp, const char *s) {
    if (!s) return 0;
    word n = 0;
    do {
        if (n >= sp - stack_floor) return 0;
    } while (s[n++]);
    sp -= n;
    for (word i = 0; i < n; ++i) memory[sp + i] = (unsigned char)s[i];
    return sp;
}

word make_stack(unsigned char *memory, word entry, word phdr, word phnum,
                const char *const argv[], word argc) {
    if (!memory || !argv || !argc || argc > max_args || !phnum || phnum > max_headers ||
        entry < image_base || entry >= image_limit || (entry & 3) ||
        phdr < image_base || phdr > image_limit - phnum * ph_size) return 0;
    word args[max_args], random = stack_top - 16;
    for (word i = 0; i < 16; ++i) memory[random + i] = (unsigned char)(31 + i * 47);
    word arch = push_string(memory, random, "aarch64");
    word home = push_string(memory, arch, "HOME=/");
    word path = push_string(memory, home, "PATH=/bin:/usr/bin");
    word sp = path;
    for (word i = argc; i; --i) {
        sp = push_string(memory, sp, argv[i - 1]);
        if (!sp) return 0;
        args[i - 1] = sp;
    }
    const word tail[] = {
        0, path, home, 0,
        3, phdr, 4, ph_size, 5, phnum, 6, page_size, 7, 0, 8, 0, 9, entry,
        11, 0, 12, 0, 13, 0, 14, 0, 15, arch, 16, 3, 17, 100, 23, 0,
        25, random, 26, 0, 31, args[0], 0, 0
    };
    word bytes = (argc + 1) * 8 + sizeof tail;
    if (bytes > sp - stack_floor) return 0;
    sp = (sp - bytes) & ~15ul;
    store_word(memory + sp, argc);
    for (word i = 0; i < argc; ++i) store_word(memory + sp + (1 + i) * 8, args[i]);
    for (word i = 0; i < sizeof tail / sizeof *tail; ++i)
        store_word(memory + sp + (1 + argc + i) * 8, tail[i]);
    return sp;
}
