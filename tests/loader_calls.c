#define BUNDLE
#define LINXNU_MODULES
#include "../macos/session.h"
#include <assert.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <time.h>

typedef unsigned long word;
enum { PAGE = 16384 };
static unsigned char *ash_text, *ash_text_end, *ash_data, *ash_data_end;
static unsigned distro_relro;
static service_fn dispatch;

static int inside(word p, word n, word base, word length) {
    return p >= base && n <= length && p - base <= length - n;
}

#include "../loader/runtime.h"

const word glibc_count = 4, bundle_count = 3;
const struct source bundle_files[] = {
    [0] = {.path = "/usr/bin/app"},
    [2] = {.path = "/usr/lib/python3.14/lib-dynload/extra.so"},
    [3] = {.path = "/usr/bin/kitty"}
};
const struct image_spec glibc_layout[] = {
    {0, 0, 2*PAGE, 512, PAGE, 0, PAGE, PAGE, PAGE, "app"},
    {PAGE, PAGE, 2*PAGE, 512, PAGE, 0, PAGE, PAGE, PAGE, "ld.so"},
    {2*PAGE, 2*PAGE, 2*PAGE, 512, PAGE, 0, PAGE, PAGE, 0, "extra.so"},
    {3*PAGE, 3*PAGE, 2*PAGE, 512, PAGE, 0, PAGE, PAGE, PAGE, "kitty"}
};
const struct program bundle_programs[] = {
    {3, 0, 0, 512, {0, 1, 2}, 2},
    {2, 0, 0, 512, {0, 1}, 2},
    {2, 0, 0, 512, {3, 1}, 2}
};

void session_code(slot low, slot high) {
    assert(low == (word)ash_text + (active == &bundle_programs[2] ? 3*PAGE : 0) && high == low + 512);
}

static int valid(word p, word n, int writing) {
    return (!writing || !glibc_readonly(p, n)) && active_range(p, n, writing);
}

static long call(word nr, word a, word b, word c, word d, word e, word f) {
    word r[9] = {a, b, c, d, e, f, [8] = nr};
    long result;
    return glibc_call(r, &result) ? result : LONG_MIN;
}

static void ready(int complete) {
    assert(glibc_complete() == complete);
    assert(call(48, -100, (word)ash_text, 0, 0, 0, 0) == (complete ? LONG_MIN : -2));
}

static void executable_link(word program, const char *expected) {
    assert(select_program(program));
    char *name = (char *)images[0].text + 128;
    char *dst = (char *)images[0].data + PAGE - 32;
    size_t n = strlen(expected);
    strcpy(name, "/proc/self/exe");
    memset(dst, '!', 32);
    assert(call(78, -1, (word)name, (word)dst, 4096, 0, 0) == (long)n);
    assert(!memcmp(dst, expected, n) && dst[n] == '!');
    memset(dst, '!', 32);
    assert(call(78, -100, (word)name, (word)dst, 4, 0, 0) == 4);
    assert(!memcmp(dst, "/usr", 4) && dst[4] == '!');
    assert(call(78, -100, (word)name, (word)dst, 0, 0, 0) == -22);
    assert(call(78, -100, (word)name, (word)dst, -1, 0, 0) == -22);
    assert(call(78, -100, (word)name, (word)name, n, 0, 0) == -14);
    assert(call(78, -100, (word)name, (word)dst + 31, n, 0, 0) == -14 && dst[31] == '!');
    strcpy(name, "/proc/self/exe2");
    assert(call(78, -100, (word)name, (word)dst, n, 0, 0) == LONG_MIN);
}

static void initialize(word program) {
    assert(!mprotect(ash_data, 3*PAGE, PROT_READ | PROT_WRITE));
    distro_relro = 0;
    assert(select_program(program));
    ready(0);
    word data = (word)ash_data;
    assert(valid(data, PAGE, 1));
    assert(call(226, data, PAGE, 1, 0, 0, 0) == 0);
    assert(!valid(data, 1, 1) && valid(data, PAGE, 0));
    assert(!glibc_readonly(data - PAGE, PAGE) && glibc_readonly(data - PAGE, PAGE + 1));
    assert(!glibc_readonly(data, 0) && glibc_readonly(0, ULONG_MAX));
    assert(!glibc_readonly((word)ash_data_end, 1));
    assert(!valid((word)ash_text - 1, 1, 0) && !valid((word)ash_data_end + 1, 1, 1));
    assert(!valid((word)ash_text, 1, 1) && !valid((word)ash_text + 512, 1, 0));
    ready(0);
    assert(call(226, data + PAGE, PAGE, 1, 0, 0, 0) == 0);
    ready(1);
}

static void module(void) {
    word name = (word)ash_text + 64, text = (word)ash_text + 2*PAGE, data = (word)ash_data + 2*PAGE;
    assert(!valid(text, 1, 0) && !valid(data, 1, 1));
    assert(call(56, -100, name + 4, 0, 0, 0, 0) == LONG_MIN);
    assert(call(56, -100, name, 2, 0, 0, 0) == LONG_MIN);
    assert(call(56, -100, name, 0, 0, 0, 0) == FILE_BASE);
    assert(call(56, -100, name, 0, 0, 0, 0) == FILE_BASE + 1);
    ready(0);
    assert(call(57, FILE_BASE, 0, 0, 0, 0, 0) == 0);
    ready(0);
    assert(call(57, FILE_BASE + 1, 0, 0, 0, 0, 0) == 0);
    ready(1);
    assert(call(56, -100, name, 0, 0, 0, 0) == FILE_BASE);
    assert(call(222, 0, PAGE, 5, 2, FILE_BASE, 0) == (long)text);
    assert(call(57, FILE_BASE, 0, 0, 0, 0, 0) == 0);
    ready(0);
    assert(valid(text, 512, 0) && !valid(data, 1, 1));
    assert(call(56, -100, name, 0, 0, 0, 0) == FILE_BASE);
    assert(call(222, data, PAGE, 3, 0x12, FILE_BASE, PAGE) == (long)data);
    assert(call(57, FILE_BASE, 0, 0, 0, 0, 0) == 0);
    ready(1);
    assert(valid(data, PAGE, 1));
    assert(call(215, text, data + PAGE - text, 0, 0, 0, 0) == 0);
    assert(!valid(text, 1, 0) && !valid(data, 1, 1));
    ready(1);
}

static void exec_data(void) {
    unsigned char *saved[MAX_IMAGES] = {0};
    unsigned char *extra = ash_data + 2*PAGE;
    memset(ash_data, 42, 3*PAGE);
    assert(!mprotect(extra, PAGE, PROT_NONE));
    assert(select_program(1) && !program_data(saved, 0));
    assert(saved[0] && saved[1] && !saved[2]);
    memset(ash_data, 76, 2*PAGE);
    initialize(1);
    assert(!mprotect(extra, PAGE, PROT_NONE));
    assert(!program_data(saved, 1));
    assert(!mprotect(extra, PAGE, PROT_READ | PROT_WRITE));
    for (word i = 0; i < 3*PAGE; ++i) assert(ash_data[i] == 42);
    extra[0] = 13;
    assert(select_program(0) && !program_data(saved, 0));
    assert(saved[2] && saved[2][0] == 13);
    memset(ash_data, 0, 3*PAGE);
    assert(!program_data(saved, 1));
    assert(ash_data[0] == 42 && ash_data[PAGE] == 42 && extra[0] == 13);
    for (word i = 0; i < MAX_IMAGES; ++i) free(saved[i]);
    puts("PASS exec restores active ELF data and leaves inactive pages untouched");
}

static word cpu_time(void) {
    struct timespec t;
    assert(!clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t));
    return (word)t.tv_sec * 1000000000 + t.tv_nsec;
}

static void ordinary(void) {
    static const word calls[] = {57, 63, 67, 80, 222, 226};
    enum { width = sizeof calls / sizeof *calls, rounds = 100000, total = rounds * width };
    word start = cpu_time();
    for (int i = 0; i < rounds; ++i)
        for (int j = 0; j < width; ++j)
            assert(call(calls[j], 3, 0, 0, 0, 3, 0) == LONG_MIN);
    word elapsed = cpu_time() - start;
    printf("Loader dispatch thread CPU %.2f ns/call across %d forwarded calls\n", (double)elapsed / total, total);
}

int main(void) {
    unsigned char *area = mmap(NULL, 10*PAGE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(area != MAP_FAILED);
    ash_text = (unsigned char *)page_end((word)area);
    ash_text_end = ash_text + 4*PAGE;
    ash_data = ash_text + 5*PAGE;
    ash_data_end = ash_data + 4*PAGE;
    strcpy((char *)ash_text, "/etc/ld.so.preload");
    strcpy((char *)ash_text + 64, bundle_files[2].path);
    executable_link(0, "/usr/bin/app");
    executable_link(2, "/usr/bin/kitty");
    executable_link(1, "/usr/bin/app");
    puts("PASS /proc/self/exe follows the active Linux executable and respects readlinkat bounds");
    exec_data();
    initialize(0);
    ordinary();
    module();
    module();
    initialize(1);
    assert(call(56, -100, (word)ash_text + 64, 0, 0, 0, 0) == LONG_MIN);
    glibc_fini();
    assert(!munmap(area, 10*PAGE));
    puts("PASS program switches, open handles, partial loads, module reloads and sealed ranges");
}
