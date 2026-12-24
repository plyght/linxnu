extern unsigned char distro_ld[] __asm__("_distro_ld");
extern unsigned char distro_ld_data[] __asm__("_distro_ld_data");
extern unsigned char distro_entry[] __asm__("_distro_entry");

static unsigned distro_relro;

static long distro_protect(word p, word n) {
    unsigned which = p == (word)ash_data ? 1 : p == (word)distro_ld_data ? 2 : 0;
    if (!which || n != PAGE || p % PAGE) return -13;
    if (mprotect((void *)p, n, PROT_READ)) return -12;
    distro_relro |= which;
    return 0;
}

static int distro_readonly(word p, word n) {
    if (n == 0) return 0;
    word bases[] = {(word)ash_data, (word)distro_ld_data};
    for (int i = 0; i < 2; ++i) {
        if ((distro_relro & (1u << i)) && p < bases[i] + PAGE &&
            (p >= bases[i] || n > bases[i] - p)) return 1;
    }
    return 0;
}
