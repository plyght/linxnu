#include "../gpu/pacing.c"
#define LINXNU_WINDOW 1
#include "../macos/winit.h"
#include <assert.h>
#include <math.h>
#include <string.h>

static void screens(void) {
    assert(lx_display_millihertz(120,1.0/120) == 120000);
    assert(lx_display_millihertz(144,1.0/144) == 120000);
    assert(lx_display_millihertz(120,1001.0/120000) == 119880);
    assert(lx_display_millihertz(60,1001.0/60000) == 59940);
    assert(lx_display_millihertz(60,1.0/60) == 60000);
    assert(lx_display_millihertz(59,1001.0/60000) == 59940);
    assert(lx_display_millihertz(60,1.0/120) == 60000);
    assert(lx_display_millihertz(24,1001.0/24000) == 23976);
    assert(lx_display_millihertz(0,1.0/90) == 90000);
    assert(lx_display_millihertz(0,0) == 60000);
    assert(lx_display_millihertz(144,NAN) == 120000);
    assert(lx_display_millihertz(75,INFINITY) == 75000);
    assert(lx_display_millihertz(90,-1) == 90000);
    assert(lx_display_millihertz(60,2.0) == 60000);
    puts("PASS AppKit screen intervals preserve fractional rates and cap requests at 120 Hz");
}

static void cadence(void) {
    struct lx_pacing p = {
        .ticks = 8,
        .links = {0,8000,16000,24000,32000,40000,48000,56000},
        .callbacks = {1000,9100,17200,25300,33400,41500,49600,57700},
        .handoffs = {1000,20000,24000,40000},
        .encoded = {3000,21000,25000,44000},
        .completed = {5000,23000,27000,46000},
        .gpu = {800,0,500,900}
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
        "Pacing callback intervals 7 samples, p50 8100 us, p95 8100 us, p99 8100 us, longest 8100 us\n"
        "Pacing Linux handoff intervals 3 samples, p50 16000 us, p95 19000 us, p99 19000 us, longest 19000 us\n"
        "Pacing handoff to encoding 4 samples, p50 1000 us, p95 4000 us, p99 4000 us, longest 4000 us\n"
        "Pacing handoff to command completion 4 samples, p50 3000 us, p95 6000 us, p99 6000 us, longest 6000 us\n"
        "Pacing Metal GPU duration 3 samples, p50 800 us, p95 900 us, p99 900 us, longest 900 us\n"
        "Pacing handoff to presentation 3 samples, p50 8000 us, p95 10000 us, p99 10000 us, longest 10000 us\n"));
    assert(!fclose(out));
}

static void missing(void) {
    struct lx_pacing p = {
        .ticks = 10,
        .links = {2,3,4,5,8,9,11,14,18,19},
        .handoffs = {1,4,7,14,16},
        .encoded = {2,0,6,15,16},
        .completed = {0,12,8,14,19},
        .gpu = {3,1,1,2,2}
    };
    unsigned long long shown[] = {2,ULLONG_MAX,9,13,18};
    struct lx_pacing_report r;
    lx_pacing_measure(&p,shown,5,&r);
    assert(!r.changed && r.held == 3 && r.unknown == 7 && r.latency.count == 3);
    assert(!r.callbacks.count);
    assert(r.encoding.count == 3 && r.completion.count == 1 && r.completion.samples[0] == 3);
    assert(r.gpu.count == 1 && r.gpu.samples[0] == 2);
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

static void summary(void) {
    const unsigned long long stamps[] = {10,8343,16677,ULLONG_MAX,40000,0,52000,52000,51999,61999};
    struct lx_intervals gaps = lx_presentations(stamps,10,0);
    assert(gaps.count == 3 && gaps.samples[0] == 8333 && gaps.samples[1] == 8334 && gaps.samples[2] == 10000);
    FILE *out = tmpfile();
    assert(out);
    lx_summary_line(out,"Metal presentation interval",&gaps);
    gaps = lx_presentations(stamps,10,10);
    assert(!gaps.count);
    lx_summary_line(out,"Metal presentation interval",&gaps);
    rewind(out);
    char result[512] = {0};
    assert(fread(result,1,sizeof result-1,out) && feof(out));
    assert(!strcmp(result,
        "Metal presentation interval, 3 samples, median 8.334 ms, 95th percentile 10.000 ms.\n"
        "Metal presentation interval unavailable. No usable timestamp pairs.\n"));
    assert(!fclose(out));
}

static void wrap(void) {
    struct lx_pacing p = {0};
    unsigned long long shown[HISTORY];
    unsigned count = HISTORY*2+13;
    for (unsigned i = 0; i < count; ++i) {
        p.handoffs[i%HISTORY] = i*2+1;
        p.encoded[i%HISTORY] = i*2+1;
        p.completed[i%HISTORY] = i*2+3;
        p.gpu[i%HISTORY] = i+1;
        shown[i%HISTORY] = i*2+2;
        p.callbacks[p.ticks%HISTORY] = i*4+2;
        p.links[p.ticks++%HISTORY] = i*2+1;
        p.callbacks[p.ticks%HISTORY] = i*4+4;
        p.links[p.ticks++%HISTORY] = i*2+2;
    }
    struct lx_pacing_report r;
    lx_pacing_measure(&p,shown,count,&r);
    assert(r.changed == HISTORY/2 && r.held == HISTORY/2-1 && r.unknown == 1);
    assert(r.latency.count == HISTORY && r.linux_frames.count == HISTORY-1 && r.display.count == HISTORY-1);
    assert(r.callbacks.count == HISTORY-1);
    assert(r.encoding.count == HISTORY && r.completion.count == HISTORY && r.gpu.count == HISTORY);
    assert(r.gpu.samples[0] == count-HISTORY+1 && r.gpu.samples[HISTORY-1] == count);
    struct lx_intervals intervals = lx_presentations(shown,count,0);
    assert(intervals.count == HISTORY-1 && intervals.samples[0] == 2 && intervals.samples[HISTORY-2] == 2);
    for (unsigned i = 0; i < HISTORY-1; ++i) {
        assert(r.callbacks.samples[i] == 2);
        assert(r.display.samples[i] == 1 && r.latency.samples[i] == 1 && r.linux_frames.samples[i] == 2);
    }
}

static void delivery(void) {
    struct lx_delivery state = {0};
    unsigned long long eager = 0;
    for (unsigned hz = 60; hz <= 120; hz += 60) {
        unsigned period = (unsigned)lx_microseconds(1.0/hz);
        for (unsigned gpu = 0; gpu <= period*2; ++gpu) {
            assert(lx_delivery_start(&state,1,1));
            ++eager;
            unsigned first = gpu <= period ? LX_WAIT_METAL : LX_WAIT_LINK;
            unsigned last = first == LX_WAIT_METAL ? LX_WAIT_LINK : LX_WAIT_METAL;
            assert(!lx_delivery_finish(&state,first));
            assert(!lx_delivery_finish(&state,first));
            assert(!lx_delivery_start(&state,1,1));
            assert(lx_delivery_finish(&state,last));
            assert(!lx_delivery_finish(&state,last) && !state.waiting);
        }
    }
    assert(eager == state.eager && !state.linked);
    assert(!lx_delivery_start(&state,1,0) && !state.waiting);
    assert(!lx_delivery_start(&state,0,0) && !state.waiting);
    assert(lx_delivery_start(&state,0,1));
    assert(state.eager == eager && state.linked == 1);
    assert(!lx_delivery_finish(&state,LX_WAIT_LINK));
    assert(lx_delivery_finish(&state,LX_WAIT_METAL));
    assert(lx_delivery_start(&state,1,1));
    assert(!lx_delivery_finish(&state,LX_WAIT_LINK) && state.waiting == LX_WAIT_METAL);
    assert(lx_delivery_finish(&state,LX_WAIT_METAL));
}

static void suspend_delivery(void) {
    struct lx_delivery state = {0};
    assert(!lx_delivery_suspend(&state));
    for (int first = 0; first <= 2; ++first) {
        assert(lx_delivery_start(&state,1,1) && !state.offscreen);
        assert(!lx_delivery_retire(&state,0) && !lx_delivery_retire(&state,1));
        if (first) assert(!lx_delivery_finish(&state,(unsigned)first));
        int suspended = lx_delivery_suspend(&state);
        assert(suspended == (first != LX_WAIT_LINK));
        if (suspended) assert(lx_delivery_finish(&state,LX_WAIT_LINK) == (first == LX_WAIT_METAL));
        assert(!lx_delivery_suspend(&state));
        if (first != LX_WAIT_METAL) {
            assert(state.waiting == LX_WAIT_METAL && !lx_delivery_retire(&state,0));
            assert(lx_delivery_finish(&state,LX_WAIT_METAL));
        }
        assert(!state.waiting && lx_delivery_retire(&state,0));
        assert(state.offscreen && !lx_delivery_retire(&state,0));
        assert(!lx_delivery_start(&state,0,1) && !lx_delivery_start(&state,1,1));
        assert(!lx_delivery_suspend(&state) && !lx_delivery_finish(&state,LX_WAIT_LINK));
        assert(lx_delivery_finish(&state,LX_WAIT_METAL));
        assert(!lx_delivery_finish(&state,LX_WAIT_METAL));
        assert(lx_delivery_start(&state,0,1) && !state.offscreen && !lx_delivery_suspend(&state));
        assert(lx_delivery_finish(&state,LX_WAIT_METAL));
    }
    assert(state.eager == 3 && state.linked == 3 && state.bypassed == 2 && state.hidden == 3);
    assert(lx_delivery_retire(&state,1) && state.offscreen && !lx_delivery_retire(&state,1));
    assert(!lx_delivery_finish(&state,LX_WAIT_LINK) && lx_delivery_finish(&state,LX_WAIT_METAL));
    assert(state.hidden == 3 && state.cancelled == 1 && !state.waiting);
}

int main(void) {
    assert(!lx_microseconds(NAN) && !lx_microseconds(INFINITY) && !lx_microseconds(-1));
    assert(!lx_microseconds(1e20) && lx_microseconds(1.0/120) == 8333);
    screens();
    cadence();
    summary();
    missing();
    wrap();
    delivery();
    suspend_delivery();
    puts("PASS hidden windows wait for Metal, release once and resume with both submission modes");
    puts("PASS one frame in flight across display ticks, Metal completions and drawable retries");
    puts("PASS display links, Linux handoffs, Metal latency, repeated frames and missing timestamps");
    return 0;
}
