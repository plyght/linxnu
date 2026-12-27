#ifdef LINXNU_VIM
#include <assert.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>

volatile int *lx_vim_start_timeout(long) __asm__("_lx_vim_start_timeout");
void lx_vim_stop_timeout(void) __asm__("_lx_vim_stop_timeout");
void lx_vim_delete_timer(void) __asm__("_lx_vim_delete_timer");
int lx_vim_timer_active(void);

static int64_t now_ns(void) {
    struct timespec now;
    assert(!clock_gettime(CLOCK_MONOTONIC, &now));
    return (int64_t)now.tv_sec * 1000000000 + now.tv_nsec;
}

static void wait_ms(long msec) {
    struct timespec left = {0, msec * 1000000};
    while (nanosleep(&left, &left)) assert(errno == EINTR);
}

static int fired(volatile int *flag) {
    return __atomic_load_n(flag, __ATOMIC_ACQUIRE);
}

static volatile int *check_expiry(void) {
    int64_t start = now_ns();
    volatile int *flag = lx_vim_start_timeout(20);
    assert(flag && !((uintptr_t)flag % 4) && lx_vim_timer_active());
    while (!fired(flag) && now_ns() - start < INT64_C(5000000000)) wait_ms(1);
    assert(fired(flag) == 1 && now_ns() - start >= 20000000);
    assert(lx_vim_timer_active());
    return flag;
}

int main(void) {
    assert(!lx_vim_timer_active());
    lx_vim_delete_timer();
    volatile int *flag = check_expiry();
    lx_vim_stop_timeout();
    assert(!lx_vim_timer_active() && !fired(flag));
    assert(check_expiry() == flag);
    assert(lx_vim_start_timeout(60000) == flag);
    assert(lx_vim_timer_active() && !fired(flag));
    lx_vim_delete_timer();
    assert(!lx_vim_timer_active() && !fired(flag));
    assert(lx_vim_start_timeout(10) == flag);
    assert(lx_vim_start_timeout(60000) == flag);
    wait_ms(35);
    assert(lx_vim_timer_active() && !fired(flag));
    assert(lx_vim_start_timeout(0) == flag);
    assert(!lx_vim_timer_active() && !fired(flag));
    assert(lx_vim_start_timeout(-1) == flag);
    assert(!lx_vim_timer_active() && !fired(flag));
    assert(lx_vim_start_timeout(LONG_MAX) == flag);
    assert(!lx_vim_timer_active() && !fired(flag));
    for (int i = 0; i < 32; i++) {
        assert(lx_vim_start_timeout(1) == flag && lx_vim_timer_active());
        lx_vim_stop_timeout();
        assert(!lx_vim_timer_active() && !fired(flag));
    }
    wait_ms(10);
    assert(!fired(flag));
    assert(check_expiry() == flag);
    lx_vim_delete_timer();
    lx_vim_stop_timeout();
    assert(!lx_vim_timer_active() && !fired(flag));
    puts("PASS Vim timeout expiry, cancellation, replacement and reuse");
}
#endif
