extern unsigned char distro_libc[] __asm__("_distro_libc");
extern unsigned char distro_libc_data[] __asm__("_distro_libc_data");
extern const char glibc_program[] __asm__("_glibc_program");
extern const struct {
    word size, text_pages, offset, file_pages, memory_end;
} glibc_layout __asm__("_glibc_layout");

static int valid(word, word, int);
enum { LIBC_FD = 120, HEADER_BYTES = 832, MAX_ARGS = 32 };
static enum {
    LIBC_NEW, LIBC_OPEN, LIBC_READ, LIBC_STAT, LIBC_TEXT,
    LIBC_GAP, LIBC_DATA, LIBC_BSS, LIBC_CLOSED, LIBC_RELRO
} glibc_state;
static int glibc_argc;
static char **glibc_argv;

static int glibc_init(int argc, char **argv) {
    if (argc < 1 || argc > MAX_ARGS) return 0;
    for (int i = 1; i < argc; ++i)
        if (strlen(argv[i]) > 4095) return 0;
    glibc_argc = argc;
    glibc_argv = argv;
    word text = (word)distro_libc, data = (word)distro_libc_data;
    return !(text % PAGE || data % PAGE) && text + glibc_layout.text_pages < data &&
           inside(data, glibc_layout.memory_end, (word)ash_data, (word)ash_data_end - (word)ash_data);
}

static word *glibc_stack(unsigned char *top) {
    const char *env[] = {"HOME=/", "PATH=/usr/bin:/bin", "PS1=linxnu> ", "LANG=C"};
    enum { ENVC = sizeof env / sizeof *env };
    word header[MAX_ARGS + ENVC + 3];
    int used = 0;
    unsigned char *cursor = top - 16;
    arc4random_buf(cursor, 16);
    header[used++] = glibc_argc;
    for (int i = 0; i < glibc_argc + ENVC; ++i) {
        if (i == glibc_argc) header[used++] = 0;
        const char *s = !i ? glibc_program : i < glibc_argc ? glibc_argv[i] : env[i - glibc_argc];
        size_t n = strlen(s) + 1;
        cursor -= n;
        memcpy(cursor, s, n);
        header[used++] = (word)cursor;
    }
    header[used++] = 0;
    const word aux[] = {
        3, (word)ash_text + 64, 4, 56, 5, ash_text[56], 6, PAGE,
        7, (word)distro_ld, 9, (word)distro_entry,
        11, 0, 12, 0, 13, 0, 14, 0, 16, 3, 17, 100, 23, 0, 25, (word)top - 16,
        31, header[1], 0, 0
    };
    word *sp = (word *)(((word)cursor - used * sizeof(word) - sizeof aux) & ~15ul);
    memcpy(sp, header, used * sizeof(word));
    memcpy(sp + used, aux, sizeof aux);
    return sp;
}

static int glibc_readonly(word p, word n) {
    word data = (word)distro_libc_data;
    return glibc_state == LIBC_RELRO && n && p < data + PAGE && (p >= data || n > data - p);
}

static long glibc_stat(word dst, word fd) {
    if (!valid(dst, 128, 1)) return -14;
    word size = fd == LIBC_FD ? glibc_layout.size : 0;
    word mode = fd == LIBC_FD ? 0100444 : 020600;
    word stat[16] = {1, fd + 1, (1ul << 32) | mode, 0, fd < 3 ? fd + 1 : 0,
                     0, size, 4096, (size + 511) / 512};
    memcpy((void *)dst, stat, sizeof stat);
    return 0;
}

static long glibc_console_stat(const word *r) {
    long rc = dispatch(r, valid, NULL, NULL);
    if (rc != -9) return rc;
    const word check[9] = {r[0], 1, [8] = 25};
    if (dispatch(check, valid, NULL, NULL) < 0) return -9;
    return glibc_stat(r[1], r[0]);
}

static int glibc_path(word address, const char *name) {
    size_t size = strlen(name) + 1;
    return valid(address, size, 0) && !memcmp((const void *)address, name, size);
}

static int glibc_call(const word *r, long *result) {
    word nr = r[8], addr = r[0], size = r[1], prot = r[2], flags = r[3];
    word text = (word)distro_libc, data = (word)distro_libc_data;
    word end = text + glibc_layout.text_pages;
    word bss = data + glibc_layout.file_pages;
    long rc = 0;
    if (nr == 80 && addr < 3) {
        rc = glibc_console_stat(r);
    } else if (nr == 278) {
        if (prot & ~3ul) rc = -22;
        else if (size > 256 || !valid(addr, size, 1)) rc = -14;
        else {
            arc4random_buf((void *)addr, size);
            rc = (long)size;
        }
    } else if (nr == 48 && (int)addr == -100 && glibc_path(size, "/etc/ld.so.preload")) {
        rc = -2;
    } else if (nr == 56 && (int)addr == -100 && prot == 02000000 &&
               glibc_path(size, "/etc/ld.so.cache")) {
        rc = -2;
    } else if (nr == 56 && (int)addr == -100 && prot == 02000000 && glibc_state == LIBC_NEW &&
               glibc_path(size, "/lib/aarch64-linux-gnu/libc.so.6")) {
        glibc_state = LIBC_OPEN;
        rc = LIBC_FD;
    } else if (nr == 63 && addr == LIBC_FD && glibc_state == LIBC_OPEN) {
        if (prot != HEADER_BYTES || !valid(size, HEADER_BYTES, 1)) rc = -14;
        else {
            memcpy((void *)size, distro_libc, HEADER_BYTES);
            glibc_state = LIBC_READ;
            rc = HEADER_BYTES;
        }
    } else if (nr == 80 && addr == LIBC_FD && glibc_state == LIBC_READ) {
        rc = glibc_stat(size, addr);
        if (!rc) glibc_state = LIBC_STAT;
    } else if (nr == 222 && r[4] == LIBC_FD && glibc_state == LIBC_STAT &&
               !addr && size == data - text + glibc_layout.memory_end &&
               prot == 5 && flags == 0x802 && !r[5]) {
        glibc_state = LIBC_TEXT;
        rc = (long)text;
    } else if (nr == 226 && glibc_state == LIBC_TEXT && !prot &&
               addr == end && size == data - end) {
        glibc_state = LIBC_GAP;
    } else if (nr == 222 && r[4] == LIBC_FD && glibc_state == LIBC_GAP &&
               addr == data && size == glibc_layout.file_pages &&
               prot == 3 && flags == 0x812 && r[5] == glibc_layout.offset) {
        glibc_state = LIBC_DATA;
        rc = (long)data;
    } else if (nr == 222 && glibc_state == LIBC_DATA && addr == bss &&
               size == glibc_layout.memory_end - glibc_layout.file_pages &&
               prot == 3 && flags == 0x32 && (int)r[4] == -1 && !r[5]) {
        glibc_state = LIBC_BSS;
        rc = (long)bss;
    } else if (nr == 57 && addr == LIBC_FD && glibc_state == LIBC_BSS) {
        glibc_state = LIBC_CLOSED;
    } else if (nr == 226 && glibc_state == LIBC_CLOSED &&
               addr == data && size == PAGE && prot == 1) {
        if (mprotect((void *)data, PAGE, PROT_READ)) rc = -12;
        else glibc_state = LIBC_RELRO;
    } else return 0;
    *result = rc;
    return 1;
}

static int glibc_complete(void) {
    return distro_relro == 3 && glibc_state == LIBC_RELRO;
}
