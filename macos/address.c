#include "address.h"
#include <limits.h>
#include <stddef.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#ifdef __APPLE__
#include <sys/sysctl.h>
#endif

typedef unsigned long word;
enum {
    PAGE = 16384, MAX_RANGES = 4096, FILE_LIMIT = 1 << 30,
    HEAP_LIMIT = 256 << 20, MOVE_LIMIT = 64 << 20, GROW_LIMIT = 1 << 20
};

struct region {
    word first, start, end, last;
    unsigned access, file_copy;
};

static struct region regions[MAX_RANGES + 2], heap;
static size_t count;
static word used, current_break;
static unsigned char heap_access[HEAP_LIMIT / PAGE];

word memory_capacity(void) {
    static word capacity;
    if (capacity) return capacity;
    word bytes = 0;
#ifdef __APPLE__
    size_t size = sizeof bytes;
    if (sysctlbyname("hw.memsize", &bytes, &size, NULL, 0) || size != sizeof bytes) bytes = 0;
#else
    long pages = sysconf(_SC_PHYS_PAGES), size = sysconf(_SC_PAGESIZE);
    if (pages > 0 && size > 0 && pages <= LONG_MAX / size) bytes = (word)pages * size;
#endif
    if (bytes < PAGE || bytes > LONG_MAX / 2) bytes = 1ul << 30;
    capacity = bytes & ~(word)(PAGE - 1);
    return capacity;
}

static word round_up(word n) {
    return (n + PAGE - 1) & ~(word)(PAGE - 1);
}

static int protection(word access) {
    return (access & 1 ? PROT_READ : 0) | (access & 2 ? PROT_WRITE : 0);
}

static int reserve(struct region *r, word bytes) {
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0 || PAGE % page) return 0;
    word length = bytes + 3 * PAGE;
    void *mapping = mmap(NULL, length, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (mapping == MAP_FAILED) return 0;
    word first = (word)mapping;
    if (!first || first > LONG_MAX - length) {
        munmap(mapping, length);
        return 0;
    }
    word start = round_up(first) + PAGE;
    *r = (struct region){first, start, start, first + length, 0, 0};
    return 1;
}

static void release(const struct region *r) {
    munmap((void *)r->first, r->last - r->first);
}

static size_t locate(word p) {
    size_t lo = 0, hi = count;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (regions[mid].end <= p) lo = mid + 1;
        else hi = mid;
    }
    return lo;
}

static int covered(word p, word end, unsigned need) {
    size_t i = locate(p);
    while (i < count && regions[i].start <= p) {
        if ((regions[i].access & need) != need) return 0;
        if (end <= regions[i].end) return 1;
        p = regions[i++].end;
    }
    return 0;
}

int memory_valid(word p, word n, int writing) {
    if (!n || p > ULONG_MAX - n) return 0;
    unsigned need = writing ? 2 : 1;
    if (p >= heap.start && p + n <= current_break) {
        word first = (p - heap.start) / PAGE;
        word last = (p + n - 1 - heap.start) / PAGE;
        for (word i = first; i <= last; ++i)
            if (!(heap_access[i] & need)) return 0;
        return 1;
    }
    return covered(p, p + n, need);
}

static void insert(size_t index, struct region r) {
    memmove(regions + index + 1, regions + index, (count - index) * sizeof r);
    regions[index] = r;
    ++count;
}

static void remove_span(size_t index, size_t n) {
    count -= n;
    memmove(regions + index, regions + index + n, (count - index) * sizeof *regions);
}

static size_t split(word p) {
    size_t index = locate(p);
    if (index < count && regions[index].start < p) {
        struct region tail = regions[index];
        regions[index].end = regions[index].last = p;
        tail.first = tail.start = p;
        insert(++index, tail);
    }
    return index;
}

static void merge(size_t index) {
    if (!index || index >= count) return;
    struct region *left = &regions[index - 1], *right = &regions[index];
    if (left->end != right->start || left->access != right->access ||
        left->file_copy != right->file_copy) return;
    left->end = right->end;
    left->last = right->last;
    remove_span(index, 1);
}

static long allocate(word n, word access, unsigned file_copy) {
    if (count >= MAX_RANGES || n > memory_capacity() - used) return -12;
    struct region r;
    word extra = n < GROW_LIMIT ? n : GROW_LIMIT;
    if (!reserve(&r, n + extra)) return -12;
    if (access && mprotect((void *)r.start, n, protection(access))) {
        release(&r);
        return -12;
    }
    r.access = (unsigned)access;
    r.file_copy = file_copy;
    r.end = r.start + n;
    insert(locate(r.start), r);
    used += n;
    return (long)r.start;
}

long memory_file(word length) {
    if (!length || length > FILE_LIMIT) return -22;
    return allocate(round_up(length), 3, 1);
}

static long replace_pages(word p, word n, unsigned access) {
    void *fresh = mmap((void *)p, n, protection(access), MAP_ANON | MAP_PRIVATE | MAP_FIXED, -1, 0);
    return fresh == MAP_FAILED ? -12 : 0;
}

static long discard(word p, word n) {
    if (p >= heap.start && p + n <= heap.end) {
        word first = (p - heap.start) / PAGE;
        unsigned access = heap_access[first];
        for (word i = 1; i < n / PAGE; ++i)
            if (heap_access[first + i] != access) return -22;
        return replace_pages(p, n, access);
    }
    size_t i = locate(p);
    if (i == count || p < regions[i].start || p + n > regions[i].end) return -12;
    if (regions[i].file_copy) return -22;
    return replace_pages(p, n, regions[i].access);
}

static long change(word p, word n, word access, int unmap) {
    word end = p + n;
    if (!unmap && p >= heap.start && end <= heap.end) {
        if (mprotect((void *)p, n, protection(access))) return -12;
        memset(heap_access + (p - heap.start) / PAGE, (int)access, n / PAGE);
        return 0;
    }
    if (!covered(p, end, 0)) return -12;
    size_t i = locate(p), j = locate(end - 1);
    int left = p != regions[i].start, right = end != regions[j].end;
    if (count - (j - i + 1) + left + right + !unmap > MAX_RANGES) return -12;
    if (unmap) {
        word first = left ? p : regions[i].first;
        word last = right ? end : regions[j].last;
        if (munmap((void *)first, last - first)) return -12;
        used -= n;
    } else if (mprotect((void *)p, n, protection(access))) return -12;
    i = split(p);
    j = split(end);
    if (unmap) {
        remove_span(i, j - i);
    } else {
        regions[i].access = (unsigned)access;
        regions[i].end = end;
        regions[i].last = regions[j - 1].last;
        remove_span(i + 1, j - i - 1);
        merge(i + 1);
        merge(i);
    }
    return 0;
}

static long resize(word p, word old, word length, word flags) {
    if (!length || length > memory_capacity() || flags & ~1ul) return -22;
    word n = round_up(length);
    size_t i = locate(p);
    if (i == count || p < regions[i].start || p + old > regions[i].end) return -14;
    if (old == n) return (long)p;
    if (n < old) {
        long rc = change(p + n, old - n, 0, 1);
        return rc ? rc : (long)p;
    }
    if (n - old > memory_capacity() - used) return -12;
    struct region *r = &regions[i];
    if (r->file_copy && n > FILE_LIMIT) return -12;
    unsigned access = r->access;
    if (p + old == r->end && r->last - r->end >= n - old + PAGE) {
        if (mprotect((void *)r->end, n - old, protection(access))) return -12;
        r->end += n - old;
        used += n - old;
        return (long)p;
    }
    if (!flags || old > MOVE_LIMIT) return -12;
    if (!(access & 1)) return -14;
    long dest = allocate(n, 3, r->file_copy);
    if (dest < 0) return dest;
    memcpy((void *)dest, (const void *)p, old);
    long rc = access == 3 ? 0 : change((word)dest, n, access, 0);
    if (!rc) rc = change(p, old, 0, 1);
    if (!rc) return dest;
    change((word)dest, n, 0, 1);
    return rc;
}

static long set_break(word requested) {
    if (!current_break) {
        if (!reserve(&heap, HEAP_LIMIT)) return 0;
        current_break = heap.start;
    }
    if (requested < heap.start || requested - heap.start > HEAP_LIMIT) return (long)current_break;
    word end = round_up(requested);
    if (end > heap.end) {
        if (end > heap.last || mprotect((void *)heap.end, end - heap.end, PROT_READ | PROT_WRITE))
            return (long)current_break;
        memset(heap_access + (heap.end - heap.start) / PAGE, 3, (end - heap.end) / PAGE);
    } else if (end < heap.end) {
        if (replace_pages(end, heap.end - end, 0)) return (long)current_break;
    }
    heap.end = end;
    current_break = requested;
    return (long)current_break;
}

long memory_call(const word *r) {
    if (!r) return -14;
    word nr = r[8], p = r[0], n = r[1], access = r[2];
    if (nr == 214) return set_break(p);
    if (nr == 233) {
        if (access != 4 || p % PAGE) return -22;
        if (!n) return 0;
    } else if (nr != 215 && nr != 216 && nr != 222 && nr != 226) return -38;
    if (!n || n > memory_capacity()) return -22;
    n = round_up(n);
    if (nr == 222) {
        if (access & ~3ul) return -13;
        if ((r[3] & ~0x24000ul) != 0x22 || (r[4] != ~0ul && r[4] != 0xfffffffful) || r[5]) return -22;
        return allocate(n, access, 0);
    }
    if (p % PAGE || p > ULONG_MAX - n) return -22;
    if (nr == 233) return discard(p, n);
    if (nr == 216) return resize(p, n, access, r[3]);
    if (nr == 226 && (access & ~3ul)) return -13;
    return change(p, n, access, nr == 215);
}

void memory_reset(void) {
    while (count) release(&regions[--count]);
    used = 0;
    if (current_break) release(&heap);
    heap = (struct region){0};
    current_break = 0;
}
