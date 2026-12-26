#include "../gpu/pacing.c"
#include <assert.h>
#include <math.h>
#include <string.h>

static void cadence(void) {
    struct lx_pacing p = {
        .ticks = 8,
        .links = {0,8000,16000,24000,32000,40000,48000,56000},
        .handoffs = {1000,20000,24000,40000}
    };
    unsigned long long shown[] = {8000,0,32000,50000};
    struct lx_pacing_report r;
    lx_pacing_measure(&p,shown,4,&r);
    assert(r.changed == 2 && r.held == 4 && r.unknown == 2);
    assert(r.display.count == 6 && r.linux_frames.count == 3 && r.latency.count == 3);
    FILE *out = tmpfile();
    assert(out);
    lx_pacing_print(out,&p,shown,4);
    rewind(out);
    char result[1024] = {0};
    assert(fread(result,1,sizeof result-1,out) && feof(out));
    assert(!strcmp(result,
        "Pacing display links 8, sampled 8, changed 2, held 4, unknown 2\n"
        "Pacing link intervals 6 samples, p50 8000 us, p95 8000 us, p99 8000 us, longest 8000 us\n"
        "Pacing Linux handoff intervals 3 samples, p50 16000 us, p95 19000 us, p99 19000 us, longest 19000 us\n"
        "Pacing handoff to presentation 3 samples, p50 8000 us, p95 10000 us, p99 10000 us, longest 10000 us\n"));
    assert(!fclose(out));
}

static void missing(void) {
    struct lx_pacing p = {
        .ticks = 10,
        .links = {2,3,4,5,8,9,11,14,18,19},
        .handoffs = {1,4,7,14,16}
    };
    unsigned long long shown[] = {2,ULLONG_MAX,9,13,18};
    struct lx_pacing_report r;
    lx_pacing_measure(&p,shown,5,&r);
    assert(!r.changed && r.held == 3 && r.unknown == 7 && r.latency.count == 3);
    shown[1] = 0;
    shown[3] = 18;
    lx_pacing_measure(&p,shown,5,&r);
    assert(r.changed == 1 && r.held == 6 && r.unknown == 3);
    p.links[2] = 3;
    p.links[3] = 1;
    lx_pacing_measure(&p,shown,0,&r);
    assert(!r.changed && !r.held && r.unknown == 10 && r.display.count == 6);
    assert(!r.linux_frames.count && !r.latency.count);
}

static void wrap(void) {
    struct lx_pacing p = {0};
    unsigned long long shown[HISTORY];
    unsigned count = HISTORY*2+13;
    for (unsigned i = 0; i < count; ++i) {
        p.handoffs[i%HISTORY] = i*2+1;
        shown[i%HISTORY] = i*2+2;
        p.links[p.ticks++%HISTORY] = i*2+1;
        p.links[p.ticks++%HISTORY] = i*2+2;
    }
    struct lx_pacing_report r;
    lx_pacing_measure(&p,shown,count,&r);
    assert(r.changed == HISTORY/2 && r.held == HISTORY/2-1 && r.unknown == 1);
    assert(r.latency.count == HISTORY && r.linux_frames.count == HISTORY-1 && r.display.count == HISTORY-1);
    for (unsigned i = 0; i < HISTORY-1; ++i) {
        assert(r.display.samples[i] == 1 && r.latency.samples[i] == 1 && r.linux_frames.samples[i] == 2);
    }
}

int main(void) {
    assert(!lx_microseconds(NAN) && !lx_microseconds(INFINITY) && !lx_microseconds(-1));
    assert(!lx_microseconds(1e20) && lx_microseconds(1.0/120) == 8333);
    cadence();
    missing();
    wrap();
    puts("PASS display links, Linux handoffs, Metal latency, repeated frames and missing timestamps");
    return 0;
}
